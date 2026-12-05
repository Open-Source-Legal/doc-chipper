"""Exceptions raised by Doc Chipper pipeline components.

Every component error carries ``is_transient`` so callers (the job worker, or
an embedding application's own task queue) can decide whether a retry could
succeed. Transient: network timeouts, 5xx or a busy 408/429 from a remote
service. Permanent: corrupt input, unsupported format, any other 4xx.

An error may also carry a ``code`` (a :data:`doc_chipper.extraction.DiagnosticCode`
such as ``"encrypted"`` or ``"corrupt"``) saying *why* in machine-readable
form, plus any diagnostics collected before the failure.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Optional

from doc_chipper.constants import TRANSIENT_HTTP_CLIENT_ERROR_STATUSES

if TYPE_CHECKING:
    from doc_chipper.extraction import Diagnostic


def is_transient_http_status(status_code: int) -> bool:
    """Whether an HTTP error status from a remote service may succeed on retry.

    4xx means the request itself was rejected, so retrying cannot help, except
    for the busy statuses in ``TRANSIENT_HTTP_CLIENT_ERROR_STATUSES`` (408,
    429). 5xx and anything else are transient.
    """
    if 400 <= status_code < 500:
        return status_code in TRANSIENT_HTTP_CLIENT_ERROR_STATUSES
    return True


class DocChipperError(Exception):
    """Base class for all component errors."""

    def __init__(
        self,
        message: str,
        is_transient: bool = True,
        code: Optional[str] = None,
        diagnostics: Optional[list[Diagnostic]] = None,
    ):
        super().__init__(message)
        self.is_transient = is_transient
        self.code = code
        self.diagnostics: list[Diagnostic] = list(diagnostics or [])


class DocumentParsingError(DocChipperError):
    """Raised when a parser cannot produce an export for a document."""


class FileConversionError(DocChipperError):
    """Raised when pre-parse file-to-PDF conversion fails."""


class DocumentThumbnailError(DocChipperError):
    """Raised when thumbnail generation fails."""


class DocumentEnrichmentError(DocChipperError):
    """Raised when an enricher fails. Enrichment is non-fatal by default."""


class ComponentNotFoundError(LookupError):
    """Raised when a component name or class path cannot be resolved."""
