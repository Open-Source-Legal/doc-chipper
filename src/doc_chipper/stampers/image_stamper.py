"""Image stamper: PNG text chunk or JPEG XMP segment, pixels untouched.

The stamp is spliced in at byte level with the standard library, so the image
is never decoded or re-encoded:

- **PNG.** A ``tEXt`` chunk with keyword ``DocChipperStamp`` right after
  ``IHDR``.
- **JPEG.** A ``docchipper:stamp`` property in the APP1 XMP segment (merged
  into an existing one, or inserted after the JFIF/Exif segments).

A robust watermark that survives re-encoding and screenshots is out of scope
for now, as are visible marks, which would need re-encoding.
"""

from __future__ import annotations

import logging
import struct
import zlib
from typing import Any, Optional

from doc_chipper.core.stamper import STAMP_KEY, BaseStamper, DocumentStampError
from doc_chipper.stampers import _xmp

logger = logging.getLogger(__name__)

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_PNG_KEYWORD = STAMP_KEY.encode("latin-1") + b"\x00"
_XMP_HEADER = b"http://ns.adobe.com/xap/1.0/\x00"
_EXIF_HEADER = b"Exif\x00\x00"
_SOI = b"\xff\xd8"
_APP0, _APP1, _SOS, _EOI = 0xE0, 0xE1, 0xDA, 0xD9
_MAX_SEGMENT = 0xFFFF - 2
# Markers without a length field.
_STANDALONE = {0x01, *range(0xD0, 0xD8)}


def _corrupt(message: str) -> DocumentStampError:
    return DocumentStampError(message, is_transient=False, code="corrupt")


# --------------------------------------------------------------------------- #
# PNG
# --------------------------------------------------------------------------- #
def _png_chunks(data: bytes) -> tuple[list[tuple[bytes, bytes]], bytes]:
    """``(type, raw chunk bytes)`` for every chunk up to IEND, plus any trailing bytes."""
    if not data.startswith(PNG_SIGNATURE):
        raise _corrupt("Not a PNG file")
    chunks, pos = [], len(PNG_SIGNATURE)
    while pos < len(data):
        if pos + 8 > len(data):
            raise _corrupt("Truncated PNG chunk header")
        (length,) = struct.unpack(">I", data[pos : pos + 4])
        kind = data[pos + 4 : pos + 8]
        end = pos + 12 + length
        if end > len(data):
            raise _corrupt("Truncated PNG chunk")
        chunks.append((kind, data[pos:end]))
        pos = end
        if kind == b"IEND":
            break
    if not chunks or chunks[0][0] != b"IHDR":
        raise _corrupt("PNG does not start with IHDR")
    return chunks, data[pos:]


def _is_stamp_chunk(kind: bytes, raw: bytes) -> bool:
    return kind == b"tEXt" and raw[8:].startswith(_PNG_KEYWORD)


def _png_chunk(kind: bytes, payload: bytes) -> bytes:
    crc = zlib.crc32(kind + payload) & 0xFFFFFFFF
    return struct.pack(">I", len(payload)) + kind + payload + struct.pack(">I", crc)


def stamp_png(data: bytes, token: str) -> bytes:
    chunks, tail = _png_chunks(data)
    chunks = [(k, raw) for k, raw in chunks if not _is_stamp_chunk(k, raw)]
    stamp = _png_chunk(b"tEXt", _PNG_KEYWORD + token.encode("latin-1"))
    return PNG_SIGNATURE + chunks[0][1] + stamp + b"".join(raw for _, raw in chunks[1:]) + tail


def read_png(data: bytes) -> Optional[str]:
    for kind, raw in _png_chunks(data)[0]:
        if _is_stamp_chunk(kind, raw):
            (length,) = struct.unpack(">I", raw[:4])
            return raw[8 + len(_PNG_KEYWORD) : 8 + length].decode("latin-1")
    return None


# --------------------------------------------------------------------------- #
# JPEG
# --------------------------------------------------------------------------- #
def _jpeg_segments(data: bytes) -> tuple[list[tuple[int, bytes]], bytes]:
    """Header segments up to (not including) SOS as ``(marker, raw)``, plus the rest."""
    if not data.startswith(_SOI):
        raise _corrupt("Not a JPEG file")
    segments, pos = [], 2
    while True:
        if pos + 2 > len(data) or data[pos] != 0xFF:
            raise _corrupt("Malformed JPEG segment")
        marker = data[pos + 1]
        if marker == 0xFF:  # fill byte
            pos += 1
            continue
        if marker in (_SOS, _EOI):
            return segments, data[pos:]
        if marker in _STANDALONE:
            segments.append((marker, data[pos : pos + 2]))
            pos += 2
            continue
        if pos + 4 > len(data):
            raise _corrupt("Truncated JPEG segment")
        (length,) = struct.unpack(">H", data[pos + 2 : pos + 4])
        end = pos + 2 + length
        if length < 2 or end > len(data):
            raise _corrupt("Truncated JPEG segment")
        segments.append((marker, data[pos:end]))
        pos = end


def _is_xmp(marker: int, raw: bytes) -> bool:
    return marker == _APP1 and raw[4:].startswith(_XMP_HEADER)


def stamp_jpeg(data: bytes, token: str) -> bytes:
    segments, rest = _jpeg_segments(data)
    existing = next((raw for m, raw in segments if _is_xmp(m, raw)), None)
    xmp = _xmp.with_stamp(existing[4 + len(_XMP_HEADER) :] if existing else None, token)
    payload = _XMP_HEADER + xmp
    if len(payload) > _MAX_SEGMENT:
        raise DocumentStampError("XMP segment would exceed 64 KiB", is_transient=False)
    segment = b"\xff" + bytes([_APP1]) + struct.pack(">H", len(payload) + 2) + payload
    if existing is not None:
        out = [segment if raw is existing else raw for _, raw in segments]
    else:
        # After JFIF (APP0) and Exif (APP1), which readers expect first.
        index = 0
        while index < len(segments) and (
            segments[index][0] == _APP0
            or (segments[index][0] == _APP1 and segments[index][1][4:].startswith(_EXIF_HEADER))
        ):
            index += 1
        out = [raw for _, raw in segments]
        out.insert(index, segment)
    return _SOI + b"".join(out) + rest


def read_jpeg(data: bytes) -> Optional[str]:
    segments, _ = _jpeg_segments(data)
    for marker, raw in segments:
        if _is_xmp(marker, raw):
            return _xmp.read_stamp(raw[4 + len(_XMP_HEADER) :])
    return None


class ImageStamper(BaseStamper):
    """Embed a stamp token in PNG or JPEG metadata without touching pixels."""

    title = "Image Stamper"
    description = (
        "Embeds a caller's token in a PNG tEXt chunk or a JPEG XMP segment. The image "
        "data is copied byte for byte, never decoded or re-encoded."
    )
    author = "Doc Chipper"
    supported_mime_types = ["image/png", "image/jpeg"]

    def _stamp_impl(self, document, token: str, **all_kwargs: Any) -> bytes:
        data = bytes(document.data)
        return stamp_png(data, token) if data.startswith(PNG_SIGNATURE) else stamp_jpeg(data, token)

    def _read_impl(self, document) -> Optional[str]:
        data = bytes(document.data)
        return read_png(data) if data.startswith(PNG_SIGNATURE) else read_jpeg(data)
