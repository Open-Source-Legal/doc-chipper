"""A small, standard-library-only caller for an extractor process.

::

    from doc_chipper.extractor import ExtractorClient

    with ExtractorClient.spawn(["--max-documents", "100"]) as client:
        client.hello()
        result = client.extract(pdf_bytes, "application/pdf", filename="a.pdf")
        result.export, result.diagnostics, result.images

Failures raise :class:`ExtractorError` carrying the server's ``transient``
flag and diagnostic ``code``.
"""

from __future__ import annotations

import itertools
import json
import socket
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, BinaryIO, Optional

from doc_chipper.extractor.protocol import (
    CHILD_PART_PREFIX,
    IMAGE_PART_PREFIX,
    Frame,
    Part,
    ProtocolError,
    read_frame,
    write_frame,
)


class ExtractorError(Exception):
    """An ``ok: false`` response."""

    def __init__(self, header: dict[str, Any]):
        error = header.get("error") or {}
        super().__init__(error.get("message", "extractor error"))
        self.type: str = error.get("type", "Error")
        self.transient: bool = bool(error.get("transient", False))
        self.code: Optional[str] = error.get("code")
        self.diagnostics: list[dict[str, Any]] = header.get("diagnostics") or []
        self.header = header


@dataclass
class ExtractResult:
    """A successful ``extract`` response, parts decoded."""

    header: dict[str, Any]
    export: dict[str, Any]
    thumbnail: Optional[Part] = None
    converted_pdf: Optional[bytes] = None
    # content hash -> image part (``images: "separate"``)
    images: dict[str, Part] = field(default_factory=dict)
    # (metadata, bytes) per child of an expanded container, in order.
    children: list[tuple[dict[str, Any], bytes]] = field(default_factory=list)

    @property
    def diagnostics(self) -> list[dict[str, Any]]:
        return self.header.get("diagnostics") or []

    @property
    def record(self) -> Optional[dict[str, Any]]:
        """The container's record, when an expander ran."""
        return self.header.get("record")

    @property
    def provenance(self) -> Optional[dict[str, Any]]:
        return self.header.get("provenance")

    @property
    def warnings(self) -> list[str]:
        return self.header.get("warnings") or []

    @classmethod
    def from_frame(cls, frame: Frame) -> ExtractResult:
        export_part = frame.part("export")
        if export_part is None:
            raise ProtocolError("extract response has no 'export' part")
        converted = frame.part("converted_pdf")
        children = []
        for meta in frame.header.get("children") or []:
            part = frame.part(f"{CHILD_PART_PREFIX}{meta['index']}")
            if part is None:
                raise ProtocolError(f"child {meta['index']} listed without a part")
            children.append((meta, part.data))
        return cls(
            header=frame.header,
            export=json.loads(export_part.data),
            thumbnail=frame.part("thumbnail"),
            converted_pdf=converted.data if converted else None,
            images={
                p.name[len(IMAGE_PART_PREFIX) :]: p
                for p in frame.parts
                if p.name.startswith(IMAGE_PART_PREFIX)
            },
            children=children,
        )


class ExtractorClient:
    """Sequential request/response over a pair of binary streams."""

    def __init__(
        self,
        reader: BinaryIO,
        writer: BinaryIO,
        *,
        process: Optional[subprocess.Popen] = None,
        sock: Optional[socket.socket] = None,
    ):
        self._reader = reader
        self._writer = writer
        self._process = process
        self._socket = sock
        self._ids = itertools.count(1)

    # --- construction -------------------------------------------------------------
    @classmethod
    def spawn(
        cls,
        args: Sequence[str] = (),
        *,
        python: str = sys.executable,
        env: Optional[dict[str, str]] = None,
        stderr: Any = None,
    ) -> ExtractorClient:
        """Start ``python -m doc_chipper.extractor --stdio [args]`` and connect to it."""
        process = subprocess.Popen(
            [python, "-m", "doc_chipper.extractor", "--stdio", *args],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=stderr,
            env=env,
        )
        assert process.stdin is not None and process.stdout is not None
        return cls(process.stdout, process.stdin, process=process)

    @classmethod
    def connect(cls, path: str) -> ExtractorClient:
        """Connect to ``doc-chipper extractor --socket PATH``."""
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.connect(path)
        return cls(sock.makefile("rb"), sock.makefile("wb"), sock=sock)

    # --- requests -----------------------------------------------------------------
    def request(self, header: dict[str, Any], parts: Optional[list[Part]] = None) -> Frame:
        """Send one request and return the raw response frame."""
        request_id = str(next(self._ids))
        write_frame(self._writer, {**header, "id": request_id}, parts)
        frame = read_frame(self._reader)
        if frame is None:
            raise ProtocolError("Extractor closed the stream without responding")
        if frame.header.get("id") not in (request_id, None):
            raise ProtocolError(
                f"Response id {frame.header.get('id')!r} does not match request {request_id!r}"
            )
        return frame

    def _checked(self, header: dict[str, Any], parts: Optional[list[Part]] = None) -> Frame:
        frame = self.request(header, parts)
        if not frame.header.get("ok"):
            raise ExtractorError(frame.header)
        return frame

    def hello(self) -> dict[str, Any]:
        return self._checked({"op": "hello"}).header

    def extract(
        self,
        data: bytes,
        mime_type: str = "",
        *,
        filename: Optional[str] = None,
        options: Optional[dict[str, Any]] = None,
        title: Optional[str] = None,
        document_id: Optional[str] = None,
    ) -> ExtractResult:
        header: dict[str, Any] = {"op": "extract", "mime_type": mime_type}
        for name, value in (
            ("filename", filename),
            ("title", title),
            ("document_id", document_id),
            ("options", options),
        ):
            if value is not None:
                header[name] = value
        frame = self._checked(header, [Part("input", data)])
        return ExtractResult.from_frame(frame)

    def stamp(
        self,
        data: bytes,
        mime_type: str,
        token: str,
        *,
        filename: Optional[str] = None,
        stamper: Optional[str] = None,
        options: Optional[dict[str, Any]] = None,
    ) -> bytes:
        """The file with ``token`` embedded (see :mod:`doc_chipper.core.stamper`)."""
        header: dict[str, Any] = {"op": "stamp", "mime_type": mime_type, "token": token}
        for name, value in (("filename", filename), ("stamper", stamper), ("options", options)):
            if value is not None:
                header[name] = value
        output = self._checked(header, [Part("input", data)]).part("output")
        if output is None:
            raise ProtocolError("stamp response has no 'output' part")
        return output.data

    def read_stamp(
        self,
        data: bytes,
        mime_type: str,
        *,
        filename: Optional[str] = None,
        stamper: Optional[str] = None,
    ) -> Optional[str]:
        """The token stamped into the file, or None."""
        header: dict[str, Any] = {"op": "read_stamp", "mime_type": mime_type}
        for name, value in (("filename", filename), ("stamper", stamper)):
            if value is not None:
                header[name] = value
        return self._checked(header, [Part("input", data)]).header.get("token")

    def shutdown(self) -> None:
        self._checked({"op": "shutdown"})

    # --- lifecycle ------------------------------------------------------------------
    def close(self, timeout: float = 10) -> Optional[int]:
        """Close the streams; for a spawned process, wait and return its exit code."""
        for stream in (self._writer, self._reader):
            try:
                stream.close()
            except (OSError, ValueError):
                pass
        if self._socket is not None:
            self._socket.close()
        if self._process is not None:
            try:
                return self._process.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                self._process.kill()
                return self._process.wait()
        return None

    def __enter__(self) -> ExtractorClient:
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()
