"""Python client for the Doc Chipper HTTP API.

    from doc_chipper.client import DocChipperClient

    with DocChipperClient("http://localhost:8000", api_key="...") as client:
        job = client.submit("contract.pdf", enrichers=["pdf_outline"])
        export = client.wait(job)                 # poll until done
        # or: for event in client.events(job): ...  (Server-Sent Events)

``submit`` returns a :class:`JobHandle` holding the job id and access key;
persist both if the result will be collected later or by another process.
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any, Optional

import httpx

TERMINAL_STATUSES = frozenset({"succeeded", "failed", "cancelled"})
DEFAULT_TIMEOUT_SECONDS = 60.0
DEFAULT_POLL_INTERVAL_SECONDS = 1.0


class DocChipperJobFailed(RuntimeError):
    def __init__(self, status: dict[str, Any]):
        error = status.get("error") or {}
        super().__init__(
            f"Job {status.get('job_id')} {status.get('status')}: {error.get('message', '')}"
        )
        self.status = status


@dataclass(frozen=True)
class JobHandle:
    job_id: str
    access_key: str


class DocChipperClient:
    def __init__(
        self,
        base_url: str,
        api_key: Optional[str] = None,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        transport: Optional[httpx.BaseTransport] = None,
    ):
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self._http = httpx.Client(
            base_url=base_url.rstrip("/"), headers=headers, timeout=timeout, transport=transport
        )

    def __enter__(self) -> "DocChipperClient":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    def close(self) -> None:
        self._http.close()

    @staticmethod
    def _key_headers(job: JobHandle) -> dict[str, str]:
        return {"X-Access-Key": job.access_key}

    def submit(
        self,
        file: str | os.PathLike[str] | bytes,
        *,
        filename: Optional[str] = None,
        mime_type: Optional[str] = None,
        parser: Optional[str] = None,
        converter: Optional[str] = None,
        enrichers: Optional[list[str]] = None,
        thumbnail: bool = False,
        settings: Optional[dict[str, dict[str, Any]]] = None,
        callback_url: Optional[str] = None,
        title: str = "",
        document_id: str = "",
        images: Optional[str] = None,
        compact_pawls: Optional[bool] = None,
        token_offsets: Optional[bool] = None,
    ) -> JobHandle:
        """Upload a document (path or bytes) and queue it for parsing.

        ``images="separate"``, ``compact_pawls`` and ``token_offsets`` opt in
        to the extractor-style output shape; the service defaults keep the
        classic export.
        """
        if isinstance(file, (bytes, bytearray)):
            data = bytes(file)
            name = filename or "document"
        else:
            with open(file, "rb") as fh:
                data = fh.read()
            name = filename or os.path.basename(os.fspath(file))
        options = {
            "parser": parser,
            "converter": converter,
            "enrichers": enrichers or [],
            "thumbnail": thumbnail,
            "settings": settings or {},
        }
        for option, value in (
            ("images", images),
            ("compact_pawls", compact_pawls),
            ("token_offsets", token_offsets),
        ):
            if value is not None:
                options[option] = value
        form: dict[str, str] = {
            "options": json.dumps(options),
            "title": title,
            "document_id": document_id,
        }
        if callback_url:
            form["callback_url"] = callback_url
        files = {"file": (name, data, mime_type or "application/octet-stream")}
        response = self._http.post("/v1/jobs", data=form, files=files)
        response.raise_for_status()
        body = response.json()
        return JobHandle(job_id=body["job_id"], access_key=body["access_key"])

    def status(self, job: JobHandle) -> dict[str, Any]:
        response = self._http.get(f"/v1/jobs/{job.job_id}", headers=self._key_headers(job))
        response.raise_for_status()
        return response.json()

    def result(self, job: JobHandle) -> dict[str, Any]:
        """The OpenContractDocExport. Raises DocChipperJobFailed unless succeeded."""
        response = self._http.get(f"/v1/jobs/{job.job_id}/result", headers=self._key_headers(job))
        if response.status_code == 409:
            raise DocChipperJobFailed(response.json())
        response.raise_for_status()
        return response.json()

    def thumbnail(self, job: JobHandle) -> bytes:
        response = self._http.get(
            f"/v1/jobs/{job.job_id}/thumbnail", headers=self._key_headers(job)
        )
        response.raise_for_status()
        return response.content

    def converted(self, job: JobHandle) -> bytes:
        """The converter's PDF output (404 when no converter ran)."""
        response = self._http.get(
            f"/v1/jobs/{job.job_id}/converted", headers=self._key_headers(job)
        )
        response.raise_for_status()
        return response.content

    def image(self, job: JobHandle, content_hash: str) -> bytes:
        """An out-of-line image referenced as ``doc-chipper-image:<content_hash>``."""
        response = self._http.get(
            f"/v1/jobs/{job.job_id}/images/{content_hash}", headers=self._key_headers(job)
        )
        response.raise_for_status()
        return response.content

    def wait(
        self,
        job: JobHandle,
        timeout: Optional[float] = None,
        poll_interval: float = DEFAULT_POLL_INTERVAL_SECONDS,
    ) -> dict[str, Any]:
        """Poll until the job finishes; return its export or raise."""
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            status = self.status(job)
            if status["status"] == "succeeded":
                return self.result(job)
            if status["status"] in TERMINAL_STATUSES:
                raise DocChipperJobFailed(status)
            if deadline is not None and time.monotonic() > deadline:
                raise TimeoutError(f"Job {job.job_id} still {status['status']}")
            time.sleep(poll_interval)

    def events(self, job: JobHandle, after: int = 0) -> Iterator[dict[str, Any]]:
        """Yield job events from the SSE stream until the job finishes."""
        headers = {**self._key_headers(job), "Accept": "text/event-stream"}
        if after:
            headers["Last-Event-ID"] = str(after)
        with self._http.stream(
            "GET", f"/v1/jobs/{job.job_id}/events", headers=headers, timeout=None
        ) as response:
            response.raise_for_status()
            data_lines: list[str] = []
            for line in response.iter_lines():
                if line.startswith("data:"):
                    data_lines.append(line[len("data:") :].strip())
                elif line == "" and data_lines:
                    event = json.loads("\n".join(data_lines))
                    data_lines = []
                    if event:
                        yield event

    def cancel(self, job: JobHandle) -> dict[str, Any]:
        response = self._http.delete(f"/v1/jobs/{job.job_id}", headers=self._key_headers(job))
        response.raise_for_status()
        return response.json()

    def components(self) -> dict[str, Any]:
        response = self._http.get("/v1/components")
        response.raise_for_status()
        return response.json()
