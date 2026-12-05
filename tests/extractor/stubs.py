"""Stub components for extractor tests, registered under fake entry-point names."""

from __future__ import annotations

import base64
import hashlib
import os
import sys
import tempfile
from typing import ClassVar, cast

from doc_chipper import registry
from doc_chipper.core.exceptions import DocumentParsingError
from doc_chipper.core.file_converter import BaseFileConverter
from doc_chipper.core.file_types import FileTypeEnum
from doc_chipper.core.parser import BaseParser
from doc_chipper.core.thumbnailer import BaseThumbnailGenerator
from doc_chipper.registry import ComponentInfo, ComponentKind
from doc_chipper.types.dicts import OpenContractDocExport
from tests.helpers import make_test_pdf


def _export(content: str, **extra) -> OpenContractDocExport:
    return cast(
        OpenContractDocExport,
        {"title": "", "content": content, "page_count": 1, "labelled_text": [], **extra},
    )


class EchoParser(BaseParser):
    """Returns the input text; records the temp dir it saw."""

    supported_file_types: ClassVar[list[FileTypeEnum]] = []

    def _parse_document_impl(self, document, **all_kwargs):
        return _export(document.data.decode("utf-8", "replace"), tempdir=tempfile.gettempdir())


class NoisyParser(BaseParser):
    """Writes to stdout both through Python and straight to fd 1."""

    supported_file_types: ClassVar[list[FileTypeEnum]] = []

    def _parse_document_impl(self, document, **all_kwargs):
        print("print() from a component")
        sys.stdout.flush()
        os.write(1, b"raw bytes on fd 1\n")
        return _export("noisy")


class TempFileParser(BaseParser):
    """Leaves a plaintext temp file behind, like a careless third-party library."""

    supported_file_types: ClassVar[list[FileTypeEnum]] = []

    def _parse_document_impl(self, document, **all_kwargs):
        fd, path = tempfile.mkstemp(suffix=".txt")
        os.write(fd, document.data)
        os.close(fd)
        return _export("kept", temp_file=path)


class EncryptedParser(BaseParser):
    supported_file_types: ClassVar[list[FileTypeEnum]] = []

    def _parse_document_impl(self, document, **all_kwargs):
        raise DocumentParsingError("PDF is encrypted", is_transient=False, code="encrypted")


class FlakyParser(BaseParser):
    supported_file_types: ClassVar[list[FileTypeEnum]] = []

    def _parse_document_impl(self, document, **all_kwargs):
        raise DocumentParsingError("upstream 503", is_transient=True)


PNG = b"\x89PNG-image-bytes"


class ImageParser(BaseParser):
    """A PDF-style export with text tokens and one inline image; reports a diagnostic."""

    supported_file_types: ClassVar[list[FileTypeEnum]] = []

    def _parse_document_impl(self, document, **all_kwargs):
        self.report("ocr_low_confidence", "low OCR confidence", page=0)
        image = {
            "x": 0,
            "y": 0,
            "width": 9,
            "height": 9,
            "text": "",
            "is_image": True,
            "format": "png",
            "content_hash": hashlib.sha256(PNG).hexdigest(),
            "base64_data": base64.b64encode(PNG).decode(),
        }
        page = {
            "page": {"width": 612, "height": 792, "index": 0},
            "tokens": [
                {"x": 1, "y": 1, "width": 5, "height": 5, "text": "Hello"},
                {"x": 7, "y": 1, "width": 5, "height": 5, "text": "world"},
                image,
            ],
        }
        return _export("Hello world", pawls_file_content=[page])


class ReportThenFailParser(BaseParser):
    supported_file_types: ClassVar[list[FileTypeEnum]] = []

    def _parse_document_impl(self, document, **all_kwargs):
        self.report("partial", "page 2 unreadable", page=1)
        raise DocumentParsingError("gave up", is_transient=False, code="corrupt")


class PdfConverter(BaseFileConverter):
    supported_extensions: ClassVar[list[str]] = ["doc"]

    def _convert_to_pdf_impl(self, file_bytes, filename, **all_kwargs):
        return make_test_pdf(1)


class PngThumbnailer(BaseThumbnailGenerator):
    def _generate_thumbnail_impl(self, txt_content, pdf_bytes, **all_kwargs):
        return b"\x89PNG-stub", "png"


STUBS: dict[ComponentKind, dict[str, str]] = {
    ComponentKind.PARSER: {
        "echo": f"{__name__}:EchoParser",
        "noisy": f"{__name__}:NoisyParser",
        "tempfile": f"{__name__}:TempFileParser",
        "encrypted": f"{__name__}:EncryptedParser",
        "flaky": f"{__name__}:FlakyParser",
        "images": f"{__name__}:ImageParser",
        "reportfail": f"{__name__}:ReportThenFailParser",
    },
    ComponentKind.CONVERTER: {"stubpdf": f"{__name__}:PdfConverter"},
    ComponentKind.THUMBNAILER: {"stubpng": f"{__name__}:PngThumbnailer"},
}


def register_stubs(setattr_=setattr) -> None:
    """Make the stubs resolvable by registered name (``allow_class_paths=False``).

    ``setattr_`` is ``monkeypatch.setattr`` in-process; subprocesses use the
    plain builtin.
    """
    original = registry._discover

    def discover(kind: ComponentKind) -> dict[str, ComponentInfo]:
        found = dict(original(kind))
        for name, target in STUBS.get(kind, {}).items():
            found[name] = ComponentInfo(kind=kind, name=name, target=target)
        return found

    setattr_(registry, "_discover", discover)
