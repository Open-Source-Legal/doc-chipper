"""Extractor wire framing: length-prefixed JSON headers followed by raw parts.

The same framing runs over stdio and Unix sockets::

    frame   := u32be header_len · header (UTF-8 JSON object) · part*
    header  := {"id": str, "op": str, ..., "parts": [{"name", "length", "type"}]}

Parts follow the header in the order the header lists them. Binary data is
never base64-encoded.

Only the standard library is used here, so an embedder can vendor this module
to talk to an extractor process.
"""

from __future__ import annotations

import json
import struct
from dataclasses import dataclass, field
from typing import Any, BinaryIO, Optional

PROTOCOL_VERSION = 1

_LENGTH = struct.Struct(">I")
# A header describes a request; it never carries document bytes.
MAX_HEADER_BYTES = 16 * 1024 * 1024
# Upper bound on all parts of one frame together.
MAX_FRAME_PART_BYTES = 4 * 1024 * 1024 * 1024
DEFAULT_PART_TYPE = "application/octet-stream"
# Response parts carrying out-of-line images are named "image:<content_hash>".
IMAGE_PART_PREFIX = "image:"
# ...and child documents of an expanded container "child:<index>".
CHILD_PART_PREFIX = "child:"


class ProtocolError(ValueError):
    """The byte stream does not follow the framing.

    After this the stream is no longer aligned on a frame boundary, so the
    connection cannot continue. A ``ValueError``, so it classifies as permanent.
    """


@dataclass
class Part:
    name: str
    data: bytes
    type: str = DEFAULT_PART_TYPE


@dataclass
class Frame:
    header: dict[str, Any]
    parts: list[Part] = field(default_factory=list)

    def part(self, name: str) -> Optional[Part]:
        for part in self.parts:
            if part.name == name:
                return part
        return None


def _read_exact(stream: BinaryIO, size: int, *, at_boundary: bool = False) -> Optional[bytes]:
    """Read exactly ``size`` bytes.

    Returns None on a clean EOF before any byte when ``at_boundary`` (the
    peer closed between frames). EOF anywhere else is a ProtocolError.
    """
    chunks: list[bytes] = []
    remaining = size
    while remaining:
        chunk = stream.read(remaining)
        if not chunk:
            if at_boundary and remaining == size:
                return None
            raise ProtocolError(f"Stream ended mid-frame ({size - remaining}/{size} bytes)")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def read_frame(stream: BinaryIO) -> Optional[Frame]:
    """Read one frame; None when the stream closed cleanly between frames.

    Raises:
        ProtocolError: On truncated or malformed frames.
    """
    raw_length = _read_exact(stream, _LENGTH.size, at_boundary=True)
    if raw_length is None:
        return None
    (header_length,) = _LENGTH.unpack(raw_length)
    if header_length > MAX_HEADER_BYTES:
        raise ProtocolError(f"Header of {header_length} bytes exceeds {MAX_HEADER_BYTES}")
    raw_header = _read_exact(stream, header_length)
    assert raw_header is not None
    try:
        header = json.loads(raw_header.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        raise ProtocolError(f"Header is not UTF-8 JSON: {e}") from e
    if not isinstance(header, dict):
        raise ProtocolError("Header must be a JSON object")
    specs = header.get("parts", [])
    if not isinstance(specs, list) or not all(_valid_part_spec(s) for s in specs):
        raise ProtocolError("Header 'parts' must be a list of {name, length, type?} objects")
    declared = sum(spec["length"] for spec in specs)
    if declared > MAX_FRAME_PART_BYTES:
        raise ProtocolError(f"Parts total {declared} bytes, over {MAX_FRAME_PART_BYTES}")
    parts = []
    for spec in specs:
        data = _read_exact(stream, spec["length"])
        assert data is not None
        parts.append(Part(spec["name"], data, spec.get("type") or DEFAULT_PART_TYPE))
    return Frame(header=header, parts=parts)


def _valid_part_spec(spec: Any) -> bool:
    return (
        isinstance(spec, dict)
        and isinstance(spec.get("name"), str)
        and isinstance(spec.get("length"), int)
        and not isinstance(spec.get("length"), bool)
        and spec["length"] >= 0
        and isinstance(spec.get("type", DEFAULT_PART_TYPE), str)
    )


def encode_frame(header: dict[str, Any], parts: Optional[list[Part]] = None) -> bytes:
    """Serialize a frame; ``header["parts"]`` is filled in from ``parts``."""
    parts = parts or []
    header = {
        **header,
        "parts": [{"name": p.name, "length": len(p.data), "type": p.type} for p in parts],
    }
    raw_header = json.dumps(header, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return b"".join([_LENGTH.pack(len(raw_header)), raw_header, *(p.data for p in parts)])


def write_frame(
    stream: BinaryIO, header: dict[str, Any], parts: Optional[list[Part]] = None
) -> None:
    stream.write(encode_frame(header, parts))
    stream.flush()
