"""PDF stamper: XMP and Info entries, optional invisible text and visible marks.

The stamp is written as an incremental update, so the original file is kept
byte for byte as a prefix of the stamped one. Restamping a stamped file
rewrites it instead: an incremental update would leave the earlier token in
the older revision.

- **XMP and Info** (always). A ``docchipper:stamp`` property in the catalog's
  XMP packet, plus a ``/DocChipperStamp`` Info entry.
- **Invisible text** (``invisible_text``, off by default). The token as render
  mode 3 text at each page's lower-left corner, so it survives tools that
  strip metadata. Text extraction sees it, so it changes the text layer.
- **Visible marks** (``visible_mark``). Drawn as a print-only Stamp
  annotation with its own appearance stream, never as page content, so the
  text layer is unchanged.
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field
from io import BytesIO
from typing import Any, Optional

from pypdf import PdfReader, PdfWriter
from pypdf.errors import PdfReadError
from pypdf.generic import (
    ArrayObject,
    BooleanObject,
    ContentStream,
    DecodedStreamObject,
    DictionaryObject,
    FloatObject,
    NameObject,
    NumberObject,
    StreamObject,
    TextStringObject,
)

from doc_chipper.core.settings_schema import PipelineSetting, SettingType
from doc_chipper.core.stamper import (
    STAMP_KEY,
    BaseStamper,
    DocumentStampError,
    validate_token,
)
from doc_chipper.stampers import _xmp

logger = logging.getLogger(__name__)

_MARKER = NameObject(f"/{STAMP_KEY}")
_FONT = NameObject("/DocChipperStampFont")
_ANNOT_PRINT_READONLY = 4 | 64
# Rough Helvetica advance width in ems, for centring marks.
_AVG_CHAR_WIDTH = 0.55


def _pdf_string(text: str) -> bytes:
    """``text`` as a literal PDF string in WinAnsi, unmappable chars as '?'."""
    raw = text.encode("cp1252", errors="replace")
    return b"(" + raw.replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)") + b")"


def _helvetica() -> DictionaryObject:
    return DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
            NameObject("/Encoding"): NameObject("/WinAnsiEncoding"),
        }
    )


def _marked_stream(writer: PdfWriter, data: bytes) -> Any:
    stream = DecodedStreamObject()
    stream[_MARKER] = BooleanObject(True)
    stream.set_data(data)
    return writer._add_object(stream)


def _is_marked(obj: Any) -> bool:
    try:
        marker = obj.get_object().get(_MARKER)
        return isinstance(marker, BooleanObject) and marker.value
    except (AttributeError, PdfReadError):
        return False


def _content_streams(page: Any) -> list[Any]:
    contents = page.get("/Contents")
    if contents is None:
        return []
    resolved = contents.get_object()
    return list(resolved) if isinstance(resolved, ArrayObject) else [contents]


def _annotations(page: Any) -> list[Any]:
    annots = page.get("/Annots")
    return list(annots.get_object()) if annots is not None else []


def _inherited(page: Any, key: str) -> Any:
    node = page
    while node is not None:
        if key in node:
            return node[key].get_object()
        node = node.get("/Parent")
        node = node.get_object() if node is not None else None
    return None


class PdfStamper(BaseStamper):
    """Embed a stamp token in a PDF's metadata, optionally with visible marks."""

    title = "PDF Stamper"
    description = (
        "Embeds a caller's token in a PDF's XMP metadata and Info dictionary as an "
        "incremental update. Optionally adds invisible text and a visible banner or "
        "diagonal mark (as an annotation, leaving the text layer unchanged)."
    )
    author = "Doc Chipper"
    supported_mime_types = ["application/pdf"]

    @dataclass
    class Settings:
        visible_mark: str = field(
            default="",
            metadata={
                "pipeline_setting": PipelineSetting(
                    setting_type=SettingType.OPTIONAL,
                    description=(
                        "Visible mark to draw: '' (none), 'banner' (top of each page) "
                        "or 'diagonal' (across each page)."
                    ),
                )
            },
        )
        visible_text: str = field(
            default="",
            metadata={
                "pipeline_setting": PipelineSetting(
                    setting_type=SettingType.OPTIONAL,
                    description="Text of the visible mark, e.g. 'Produced to Acme LLP'.",
                )
            },
        )
        invisible_text: bool = field(
            default=False,
            metadata={
                "pipeline_setting": PipelineSetting(
                    setting_type=SettingType.OPTIONAL,
                    description=(
                        "Also write the token as invisible text on each page. It survives "
                        "metadata stripping, but text extraction sees it, so it changes the "
                        "text layer."
                    ),
                )
            },
        )

    def _open(self, data: bytes) -> PdfReader:
        try:
            reader = PdfReader(BytesIO(data))
            encrypted = reader.is_encrypted
        except (PdfReadError, ValueError, OSError) as e:
            raise DocumentStampError(
                f"Not a readable PDF: {e}", is_transient=False, code="corrupt"
            ) from e
        if encrypted:
            raise DocumentStampError("PDF is encrypted", is_transient=False, code="encrypted")
        return reader

    def _read_impl(self, document) -> Optional[str]:
        reader = self._open(bytes(document.data))
        return self._read_token(reader)

    def _read_token(self, reader: PdfReader) -> Optional[str]:
        try:
            metadata = reader.trailer["/Root"].get_object().get("/Metadata")
            if metadata is not None:
                token = _xmp.read_stamp(metadata.get_object().get_data())
                if token is not None:
                    return token
            info = reader.metadata or {}
            value = info.get(f"/{STAMP_KEY}")
            if value is not None:
                return str(value)
            # Metadata strippers leave the marked invisible content streams.
            # Inspect only those streams, never ordinary document text.
            for page in reader.pages:
                for stream in _content_streams(page):
                    if _is_marked(stream):
                        for operands, operator in ContentStream(stream, reader).operations:
                            if operator == b"Tj" and isinstance(operands[0], TextStringObject):
                                return validate_token(str(operands[0]))
            return None
        except (PdfReadError, KeyError, ValueError) as e:
            raise DocumentStampError(
                f"Could not read PDF metadata: {e}", is_transient=False, code="corrupt"
            ) from e

    def _stamp_impl(self, document, token: str, **all_kwargs: Any) -> bytes:
        data = bytes(document.data)
        reader = self._open(data)
        restamp = self._read_token(reader) is not None or any(
            _is_marked(mark)
            for page in reader.pages
            for mark in [*_content_streams(page), *_annotations(page)]
        )
        try:
            if restamp:
                writer = self._without_marks(data)
            else:
                writer = PdfWriter(BytesIO(data), incremental=True)
            self._write_metadata(writer, token)
            for page in writer.pages:
                if all_kwargs.get("invisible_text"):
                    self._add_invisible_text(writer, page, token)
                if all_kwargs.get("visible_mark"):
                    self._add_visible_mark(
                        writer, page, all_kwargs["visible_mark"], all_kwargs["visible_text"]
                    )
            out = BytesIO()
            writer.write(out)
        except (PdfReadError, KeyError, ValueError, TypeError) as e:
            raise DocumentStampError(
                f"Could not stamp PDF: {e}", is_transient=False, code="corrupt"
            ) from e
        return out.getvalue()

    # --- metadata ---------------------------------------------------------------
    def _write_metadata(self, writer: PdfWriter, token: str) -> None:
        writer.add_metadata({f"/{STAMP_KEY}": token})
        root = writer._root_object
        existing = root.get("/Metadata")
        if existing is not None:
            stream = existing.get_object()
            stream.set_data(_xmp.with_stamp(stream.get_data(), token))
            return
        stream = DecodedStreamObject()
        stream[NameObject("/Type")] = NameObject("/Metadata")
        stream[NameObject("/Subtype")] = NameObject("/XML")
        stream.set_data(_xmp.with_stamp(None, token))
        root[NameObject("/Metadata")] = writer._add_object(stream)

    # --- page marks -------------------------------------------------------------
    def _without_marks(self, data: bytes) -> PdfWriter:
        """A full rewrite of ``data`` without an earlier stamp's page marks.

        Cloning copies only objects reachable from the catalog, so a second
        clone after unlinking the marks leaves the earlier token behind.
        """
        writer = PdfWriter(clone_from=self._open(data))
        self._remove_marks(writer)
        unlinked = BytesIO()
        writer.write(unlinked)
        return PdfWriter(clone_from=PdfReader(unlinked))

    def _remove_marks(self, writer: PdfWriter) -> None:
        """Unlink the content streams and annotations of an earlier stamp."""
        for page in writer.pages:
            contents = _content_streams(page)
            if any(_is_marked(c) for c in contents):
                kept = [c for c in contents if not _is_marked(c)]
                page[NameObject("/Contents")] = ArrayObject(kept)
            annots = _annotations(page)
            if any(_is_marked(a) for a in annots):
                kept = [a for a in annots if not _is_marked(a)]
                page[NameObject("/Annots")] = ArrayObject(kept)

    def _add_invisible_text(self, writer: PdfWriter, page: Any, token: str) -> None:
        resources = _inherited(page, "/Resources")
        resources = DictionaryObject(resources or {})
        fonts = resources.get("/Font")
        fonts = DictionaryObject(fonts.get_object() if fonts is not None else {})
        fonts[_FONT] = writer._add_object(_helvetica())
        resources[NameObject("/Font")] = fonts
        page[NameObject("/Resources")] = resources

        box = page.cropbox
        text = (
            f"Q\nq BT 3 Tr {_FONT} 1 Tf "
            f"{float(box.left) + 1:.2f} {float(box.bottom) + 1:.2f} Td ".encode()
            + _pdf_string(token)
            + b" Tj ET Q\n"
        )
        streams = _content_streams(page)
        page[NameObject("/Contents")] = ArrayObject(
            [_marked_stream(writer, b"q\n"), *streams, _marked_stream(writer, text)]
        )

    def _add_visible_mark(self, writer: PdfWriter, page: Any, kind: str, text: str) -> None:
        box = page.cropbox
        left, bottom = float(box.left), float(box.bottom)
        width, height = float(box.width), float(box.height)
        label = _pdf_string(text)
        chars = max(len(text), 1)
        if kind == "banner":
            size = 10.0
            band = 20.0
            rect = (left, bottom + height - band, left + width, bottom + height)
            x = max((width - _AVG_CHAR_WIDTH * size * chars) / 2, 4.0)
            ops = f"BT {_FONT} {size:.2f} Tf 0.35 g {x:.2f} 6 Td ".encode() + label + b" Tj ET"
        else:
            angle = math.atan2(height, width)
            diagonal = math.hypot(width, height)
            size = min(96.0, 0.8 * diagonal / (_AVG_CHAR_WIDTH * chars))
            half_width = _AVG_CHAR_WIDTH * size * chars / 2
            cos, sin = math.cos(angle), math.sin(angle)
            # Start so the text's centre sits on the page's centre.
            x = width / 2 - cos * half_width + sin * size * 0.35
            y = height / 2 - sin * half_width - cos * size * 0.35
            rect = (left, bottom, left + width, bottom + height)
            ops = (
                f"/DocChipperStampGS gs BT {_FONT} {size:.2f} Tf 0.5 g "
                f"{cos:.4f} {sin:.4f} {-sin:.4f} {cos:.4f} {x:.2f} {y:.2f} Tm ".encode()
                + label
                + b" Tj ET"
            )
        appearance = StreamObject()
        appearance.update(
            {
                NameObject("/Type"): NameObject("/XObject"),
                NameObject("/Subtype"): NameObject("/Form"),
                NameObject("/BBox"): ArrayObject(
                    [FloatObject(0), FloatObject(0), FloatObject(rect[2] - rect[0])]
                    + [FloatObject(rect[3] - rect[1])]
                ),
                NameObject("/Resources"): DictionaryObject(
                    {
                        NameObject("/Font"): DictionaryObject(
                            {_FONT: writer._add_object(_helvetica())}
                        ),
                        NameObject("/ExtGState"): DictionaryObject(
                            {
                                NameObject("/DocChipperStampGS"): DictionaryObject(
                                    {NameObject("/ca"): FloatObject(0.3)}
                                )
                            }
                        ),
                    }
                ),
            }
        )
        appearance.set_data(b"q " + ops + b" Q")
        annotation = DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Annot"),
                NameObject("/Subtype"): NameObject("/Stamp"),
                NameObject("/Rect"): ArrayObject([FloatObject(v) for v in rect]),
                NameObject("/F"): NumberObject(_ANNOT_PRINT_READONLY),
                NameObject("/AP"): DictionaryObject(
                    {NameObject("/N"): writer._add_object(appearance)}
                ),
                _MARKER: BooleanObject(True),
            }
        )
        kept = _annotations(page)
        page[NameObject("/Annots")] = ArrayObject([*kept, writer._add_object(annotation)])
