"""Tests for the thumbnail generators and the text-thumbnail renderer.

Ported from OpenContracts' ``test_thumbnails.py`` (which drove the
``extract_thumbnail`` Celery task and asserted on the saved ``Document.icon``)
and ``test_text_thumbnails.py`` (``create_text_thumbnail``). Doc Chipper has no
task or icon field, so the thumbnailers are exercised through
``generate_thumbnail(document)`` and the returned image bytes are inspected.
"""

import io
import shutil
import zipfile
from typing import Any, ClassVar, Optional

import pytest
from PIL import Image

from doc_chipper.constants import DOCX_MIME_TYPE
from doc_chipper.core.document import DocumentInput
from doc_chipper.core.file_types import FileTypeEnum
from doc_chipper.core.thumbnailer import (
    DEFAULT_THUMBNAIL_DIMENSIONS,
    BaseThumbnailGenerator,
)
from doc_chipper.thumbnailers.docx_thumbnailer import DocxThumbnailGenerator
from doc_chipper.thumbnailers.pdf_thumbnailer import PdfThumbnailGenerator
from doc_chipper.thumbnailers.text_thumbnailer import TextThumbnailGenerator
from doc_chipper.utils.files import create_text_thumbnail
from tests.helpers import SAMPLE_PDF_FILE_ONE_PATH, pdf_document, text_document

DEFAULT_SIZE = (DEFAULT_THUMBNAIL_DIMENSIONS["width"], DEFAULT_THUMBNAIL_DIMENSIONS["height"])
WHITE = (255, 255, 255)

requires_poppler = pytest.mark.skipif(
    shutil.which("pdftoppm") is None,
    reason="poppler (pdftoppm) is not installed; pdf2image cannot rasterise PDFs",
)

WORD_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


def _open_image(image_bytes: bytes) -> Image.Image:
    img = Image.open(io.BytesIO(image_bytes))
    img.load()
    return img


def _has_non_white_pixels(img: Image.Image) -> bool:
    return any(p != WHITE for p in img.convert("RGB").get_flattened_data())


def _make_docx(paragraphs: list[str], thumbnail: Optional[tuple[str, bytes]] = None) -> bytes:
    """Build a minimal DOCX zip with ``word/document.xml`` and an optional
    embedded ``docProps`` thumbnail."""
    runs = "".join(f"<w:p><w:r><w:t>{text}</w:t></w:r></w:p>" for text in paragraphs)
    document_xml = (
        f'<?xml version="1.0" encoding="UTF-8"?>'
        f'<w:document xmlns:w="{WORD_NS}"><w:body>{runs}</w:body></w:document>'
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("word/document.xml", document_xml)
        if thumbnail is not None:
            zf.writestr(*thumbnail)
    return buf.getvalue()


def _png_bytes(size: tuple[int, int], color: str = "red") -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color=color).save(buf, format="PNG")
    return buf.getvalue()


# --------------------------------------------------------------------------- #
# create_text_thumbnail (ported from test_text_thumbnails.py)
# --------------------------------------------------------------------------- #
class TestCreateTextThumbnail:
    def test_image_creation(self):
        assert isinstance(create_text_thumbnail("Test"), Image.Image)

    def test_image_size(self):
        width, height = 400, 500
        img = create_text_thumbnail("Test", width=width, height=height)
        assert img.size == (width, height)

    def test_text_presence(self):
        img = create_text_thumbnail("Hello, World!")
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        # Check for any non-white pixels instead of just black
        assert _has_non_white_pixels(_open_image(buf.getvalue())), (
            "No non-white pixels found, text might be missing"
        )

    def test_empty_text(self):
        assert isinstance(create_text_thumbnail(""), Image.Image)

    def test_long_text(self):
        assert isinstance(create_text_thumbnail("This is a very long text. " * 100), Image.Image)

    def test_custom_font_size(self):
        img1 = create_text_thumbnail("Test", font_size=12)
        img2 = create_text_thumbnail("Test", font_size=24)
        assert list(img1.get_flattened_data()) != list(img2.get_flattened_data())

    def test_custom_margins(self):
        img1 = create_text_thumbnail("Test", margin=10)
        img2 = create_text_thumbnail("Test", margin=50)
        assert list(img1.get_flattened_data()) != list(img2.get_flattened_data())


# --------------------------------------------------------------------------- #
# BaseThumbnailGenerator.generate_thumbnail contract
# --------------------------------------------------------------------------- #
class _RecordingThumbnailer(BaseThumbnailGenerator):
    """Records what generate_thumbnail forwards and returns a sized PNG."""

    title = "Recording Thumbnailer"
    supported_file_types: ClassVar[list[FileTypeEnum]] = [FileTypeEnum.PDF, FileTypeEnum.TXT]

    def _generate_thumbnail_impl(self, txt_content, pdf_bytes, **all_kwargs: Any):
        self.received = (txt_content, pdf_bytes, dict(all_kwargs))
        return _png_bytes((all_kwargs["width"], all_kwargs["height"])), "png"


class TestGenerateThumbnailContract:
    def test_pdf_document_passes_bytes_not_text(self):
        thumbnailer = _RecordingThumbnailer()
        image_bytes, ext = thumbnailer.generate_thumbnail(pdf_document(b"%PDF-1.4 x"))
        txt_content, pdf_bytes, kwargs = thumbnailer.received
        assert txt_content is None
        assert pdf_bytes == b"%PDF-1.4 x"
        assert kwargs == DEFAULT_THUMBNAIL_DIMENSIONS
        assert ext == "png"
        assert _open_image(image_bytes).size == DEFAULT_SIZE

    def test_text_document_passes_decoded_text(self):
        thumbnailer = _RecordingThumbnailer()
        thumbnailer.generate_thumbnail(text_document("hello thumbnail"))
        assert thumbnailer.received[0] == "hello thumbnail"

    @pytest.mark.parametrize(
        ("width", "height"),
        [(400, 400), (600, 400), (400, 600)],
        ids=["square", "landscape", "portrait"],
    )
    def test_merge_order_defaults_settings_then_kwargs(self, width, height):
        thumbnailer = _RecordingThumbnailer(component_settings={"width": width, "extra": 1})
        image_bytes, _ = thumbnailer.generate_thumbnail(pdf_document(b"x"), height=height)
        assert thumbnailer.received[2] == {"width": width, "height": height, "extra": 1}
        assert _open_image(image_bytes).size == (width, height)

    def test_supports(self):
        thumbnailer = _RecordingThumbnailer()
        assert thumbnailer.supports(pdf_document(b"x"))
        assert not thumbnailer.supports(
            DocumentInput(data=b"x", filename="a.docx", mime_type=DOCX_MIME_TYPE)
        )


# --------------------------------------------------------------------------- #
# TextThumbnailGenerator
# --------------------------------------------------------------------------- #
class TestTextThumbnailGenerator:
    def test_txt_thumbnail_default_dimensions(self):
        result = TextThumbnailGenerator().generate_thumbnail(
            text_document("This is a sample text for thumbnail extraction.")
        )
        assert result is not None
        image_bytes, ext = result
        assert ext == "png"
        img = _open_image(image_bytes)
        assert img.size == DEFAULT_SIZE
        assert img.mode == "RGB"
        assert _has_non_white_pixels(img)

    def test_txt_thumbnail_custom_dimensions(self):
        image_bytes, _ = TextThumbnailGenerator().generate_thumbnail(
            text_document("sized"), width=200, height=120
        )
        assert _open_image(image_bytes).size == (200, 120)

    def test_empty_text_yields_none(self):
        assert TextThumbnailGenerator().generate_thumbnail(text_document("")) is None

    def test_non_text_document_yields_none(self):
        # Non text-like input carries no decoded text, so nothing is rendered.
        assert TextThumbnailGenerator().generate_thumbnail(pdf_document(b"%PDF-1.4")) is None


# --------------------------------------------------------------------------- #
# PdfThumbnailGenerator
# --------------------------------------------------------------------------- #
class TestPdfThumbnailGenerator:
    @requires_poppler
    def test_pdf_thumbnail_default_dimensions(self):
        document = pdf_document(SAMPLE_PDF_FILE_ONE_PATH.read_bytes())
        result = PdfThumbnailGenerator().generate_thumbnail(document)
        assert result is not None
        image_bytes, ext = result
        assert ext == "jpg"
        img = _open_image(image_bytes)
        assert img.format == "JPEG"
        assert img.size == DEFAULT_SIZE

    @requires_poppler
    def test_pdf_thumbnail_dimensions_from_settings(self):
        document = pdf_document(SAMPLE_PDF_FILE_ONE_PATH.read_bytes())
        thumbnailer = PdfThumbnailGenerator(component_settings={"width": 150, "height": 150})
        image_bytes, _ = thumbnailer.generate_thumbnail(document)
        assert _open_image(image_bytes).size == (150, 150)

    def test_empty_bytes_yields_none(self):
        assert PdfThumbnailGenerator().generate_thumbnail(pdf_document(b"")) is None

    def test_corrupt_pdf_yields_none(self):
        assert PdfThumbnailGenerator().generate_thumbnail(pdf_document(b"not a pdf")) is None


# --------------------------------------------------------------------------- #
# DocxThumbnailGenerator
# --------------------------------------------------------------------------- #
def _docx_document(data: bytes) -> DocumentInput:
    return DocumentInput(data=data, filename="test.docx", mime_type=DOCX_MIME_TYPE)


class TestDocxThumbnailGenerator:
    def test_embedded_thumbnail_is_returned_verbatim(self):
        embedded = _png_bytes((64, 48))
        data = _make_docx(["Body text"], thumbnail=("docProps/thumbnail.png", embedded))
        assert DocxThumbnailGenerator().generate_thumbnail(_docx_document(data)) == (
            embedded,
            "png",
        )

    def test_embedded_jpeg_thumbnail_extension(self):
        data = _make_docx(["Body"], thumbnail=("docProps/thumbnail.jpeg", b"jpegbytes"))
        assert DocxThumbnailGenerator().generate_thumbnail(_docx_document(data)) == (
            b"jpegbytes",
            "jpeg",
        )

    def test_emf_thumbnail_ignored_falls_back_to_text(self):
        data = _make_docx(["Fallback body text"], thumbnail=("docProps/thumbnail.emf", b"emf"))
        image_bytes, ext = DocxThumbnailGenerator().generate_thumbnail(_docx_document(data))
        assert ext == "png"
        assert _open_image(image_bytes).size == DEFAULT_SIZE

    def test_text_fallback_renders_document_text(self):
        data = _make_docx(["First paragraph", "Second paragraph"])
        image_bytes, ext = DocxThumbnailGenerator().generate_thumbnail(
            _docx_document(data), width=250, height=200
        )
        assert ext == "png"
        img = _open_image(image_bytes)
        assert img.size == (250, 200)
        assert _has_non_white_pixels(img)

    def test_extract_text_preview_truncates(self):
        data = _make_docx(["abcdefghij"] * 10)
        preview = DocxThumbnailGenerator._extract_text_preview(data, max_chars=25)
        assert preview is not None
        assert len(preview) == 25
        assert preview.startswith("abcdefghij abcdefghij")

    def test_not_a_zip_yields_none(self):
        assert DocxThumbnailGenerator().generate_thumbnail(_docx_document(b"garbage")) is None

    def test_zip_without_document_xml_yields_none(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("other.txt", "x")
        assert DocxThumbnailGenerator().generate_thumbnail(_docx_document(buf.getvalue())) is None
