"""Exceptions raised by Gremlins pipeline components.

Every component error carries ``is_transient`` so callers (the job worker, or
an embedding application's own task queue) can decide whether a retry could
succeed. Transient: network timeouts, 5xx from a remote service. Permanent:
corrupt input, unsupported format, 4xx from a remote service.
"""


class GremlinsError(Exception):
    """Base class for all component errors."""

    def __init__(self, message: str, is_transient: bool = True):
        super().__init__(message)
        self.is_transient = is_transient


class DocumentParsingError(GremlinsError):
    """Raised when a parser cannot produce an export for a document."""


class FileConversionError(GremlinsError):
    """Raised when pre-parse file-to-PDF conversion fails."""


class DocumentThumbnailError(GremlinsError):
    """Raised when thumbnail generation fails."""


class DocumentEnrichmentError(GremlinsError):
    """Raised when an enricher fails. Enrichment is non-fatal by default."""


class ComponentNotFoundError(LookupError):
    """Raised when a component name or class path cannot be resolved."""
