"""Stub components for extractor tests, registered under fake entry-point names."""

from __future__ import annotations

import os
import sys
import tempfile
from typing import ClassVar, cast

from gremlins import registry
from gremlins.core.exceptions import DocumentParsingError
from gremlins.core.file_converter import BaseFileConverter
from gremlins.core.file_types import FileTypeEnum
from gremlins.core.parser import BaseParser
from gremlins.core.thumbnailer import BaseThumbnailGenerator
from gremlins.registry import ComponentInfo, ComponentKind
from gremlins.types.dicts import OpenContractDocExport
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
