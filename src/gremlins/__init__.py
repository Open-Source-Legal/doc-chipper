"""Gremlins: stateless document parsing.

Library use::

    from gremlins import DocumentInput, get_parser

    parser = get_parser("text")
    export = parser.parse_document(DocumentInput.from_path("contract.txt"))

    from gremlins import extract

    extraction = extract(DocumentInput.from_path("contract.pdf"))
    extraction.export, extraction.diagnostics, extraction.images

Stateless worker process: ``gremlins extractor`` (``gremlins.extractor``).
Service use: see ``gremlins.service`` (HTTP API) and ``gremlins.client``.
"""

from gremlins.core.document import DocumentInput
from gremlins.core.exceptions import (
    DocumentEnrichmentError,
    DocumentParsingError,
    DocumentThumbnailError,
    FileConversionError,
    GremlinsError,
)
from gremlins.extraction import Diagnostic, Extraction, classify_error

__version__ = "0.1.0"


def get_parser(name, component_settings=None):
    """Instantiate a parser by registered name or dotted class path."""
    from gremlins.registry import get_parser as _get_parser

    return _get_parser(name, component_settings)


def extract(document, options=None, progress=None):
    """Run the pipeline for one document and return an :class:`Extraction`.

    ``options`` is a :class:`gremlins.options.PipelineOptions` (default:
    route by file type, no enrichers, no thumbnail).
    """
    from gremlins.pipeline import extract as _extract

    return _extract(document, options, progress)


__all__ = [
    "Diagnostic",
    "DocumentInput",
    "DocumentEnrichmentError",
    "DocumentParsingError",
    "DocumentThumbnailError",
    "Extraction",
    "FileConversionError",
    "GremlinsError",
    "classify_error",
    "extract",
    "get_parser",
    "__version__",
]
