"""
Base class for file converters — components that turn formats the parsers do
not natively handle (e.g. .doc, .rtf, .odt, .pptx) into PDF *before* the parser
stage runs.

Conversion is extension-keyed: a converter declares ``supported_extensions``
and callers may narrow them via the ``convert_extensions`` setting. Natively
parsed formats (:data:`NATIVE_PIPELINE_EXTENSIONS`) are never converted. After
conversion the document is a PDF and the regular PDF parser takes over.
"""

from __future__ import annotations

import logging
import os
from abc import ABC, abstractmethod
from typing import Any, ClassVar

from doc_chipper.constants import PDF_MIME_TYPE
from doc_chipper.core.document import DocumentInput
from doc_chipper.core.exceptions import FileConversionError
from doc_chipper.core.file_types import NATIVE_PIPELINE_EXTENSIONS

from .base_component import PipelineComponentBase

logger = logging.getLogger(__name__)


def normalize_extension(value: str) -> str:
    """Normalize a file extension: strip whitespace and leading dots, lowercase."""
    return value.strip().lstrip(".").lower()


def extension_for_filename(filename: str) -> str:
    """Return the normalized extension of ``filename`` ('' when it has none)."""
    return normalize_extension(os.path.splitext(filename or "")[1])


class BaseFileConverter(PipelineComponentBase, ABC):
    """
    Abstract base file converter. Converters should inherit from this class.

    Subclasses declare ``supported_extensions`` (the formats they can turn
    into PDF) and implement :meth:`_convert_to_pdf_impl`. The active set of
    extensions is further narrowed by the ``convert_extensions`` component
    setting (comma-separated; empty = all supported) and always excludes
    :data:`NATIVE_PIPELINE_EXTENSIONS` so natively-parsed formats (pdf, txt,
    docx, md) can never be routed through conversion.
    """

    # Lowercase extensions WITHOUT a leading dot (e.g. "doc", "rtf").
    supported_extensions: ClassVar[list[str]] = []

    def __init__(self, **kwargs):
        """
        Initializes the converter.
        Kwargs are passed to the superclass constructor (PipelineComponentBase).
        """
        super().__init__(**kwargs)

    @abstractmethod
    def _convert_to_pdf_impl(self, file_bytes: bytes, filename: str, **all_kwargs) -> bytes | None:
        """
        Abstract internal method to convert a file to PDF.
        Concrete subclasses must implement this method.

        Args:
            file_bytes: Raw bytes of the source file.
            filename: Original filename (its extension tells the conversion
                backend which import filter to use).
            **all_kwargs: All keyword arguments, including component settings
                and direct call-time arguments.

        Returns:
            The converted PDF bytes, or None if conversion produced nothing.

        Raises:
            FileConversionError: On conversion failure (with ``is_transient``
                set per the transient/permanent contract).
        """
        pass

    def convert_to_pdf(self, file_bytes: bytes, filename: str, **direct_kwargs) -> bytes | None:
        """
        Convert a file to PDF, automatically injecting component settings.

        Args:
            file_bytes: Raw bytes of the source file.
            filename: Original filename.
            **direct_kwargs: Call-time arguments that override component
                settings.

        Returns:
            The converted PDF bytes, or None if conversion failed.
        """
        merged_kwargs = {**self.get_component_settings(), **direct_kwargs}
        return self._convert_to_pdf_impl(file_bytes, filename, **merged_kwargs)

    def get_enabled_extensions(self) -> frozenset[str]:
        """
        Resolve the set of extensions this converter is active for.

        Intersection of ``supported_extensions`` with the ``convert_extensions``
        component setting (comma-separated extension list; empty means "every
        supported extension"), always excluding native pipeline extensions.

        Returns:
            Frozen set of normalized extensions (no leading dots).
        """
        supported = {
            normalize_extension(ext) for ext in self.supported_extensions
        } - NATIVE_PIPELINE_EXTENSIONS

        configured_raw = ""
        settings_obj = self.settings
        if settings_obj is not None:
            configured_raw = getattr(settings_obj, "convert_extensions", "") or ""

        requested = {
            normalize_extension(part) for part in configured_raw.split(",") if part.strip()
        }
        if not requested:
            return frozenset(supported)
        return frozenset(supported & requested)

    def can_convert(self, document: DocumentInput) -> bool:
        """Whether this converter is enabled for ``document``'s extension."""
        if document.mime_type == PDF_MIME_TYPE:
            return False
        return extension_for_filename(document.filename) in self.get_enabled_extensions()

    def convert(self, document: DocumentInput, **kwargs: Any) -> DocumentInput:
        """Convert ``document`` to PDF and return the converted document.

        Raises:
            FileConversionError: When conversion fails or yields no bytes.
        """
        logger.info(
            "Converting %s (%s) to PDF with %s",
            document.label,
            document.mime_type,
            self.__class__.__name__,
        )
        pdf_bytes = self.convert_to_pdf(bytes(document.data), document.filename, **kwargs)
        if not pdf_bytes:
            # Transient, matching OpenContracts: an empty response is usually a
            # conversion-service hiccup rather than a property of the file.
            raise FileConversionError(
                f"{self.__class__.__name__} produced no PDF for {document.label}",
                is_transient=True,
            )
        converted = document.with_data(
            pdf_bytes, filename=f"{document.stem}.pdf", mime_type=PDF_MIME_TYPE
        )
        # Keep the source's provenance on the converted document.
        converted.metadata.setdefault("source_filename", document.filename)
        converted.metadata.setdefault("source_mime_type", document.mime_type)
        return converted
