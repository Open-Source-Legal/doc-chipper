"""Doc Chipper: stateless document parsing.

Library use::

    from doc_chipper import DocumentInput, get_parser

    parser = get_parser("text")
    export = parser.parse_document(DocumentInput.from_path("contract.txt"))

    from doc_chipper import extract

    extraction = extract(DocumentInput.from_path("contract.pdf"))
    extraction.export, extraction.diagnostics, extraction.images

Stateless worker process: ``doc-chipper extractor`` (``doc_chipper.extractor``).
Service use: see ``doc_chipper.service`` (HTTP API) and ``doc_chipper.client``.
"""

from doc_chipper.core.document import DocumentInput
from doc_chipper.core.exceptions import (
    DocChipperError,
    DocumentEnrichmentError,
    DocumentParsingError,
    DocumentThumbnailError,
    FileConversionError,
)
from doc_chipper.extraction import Diagnostic, Extraction, classify_error

__version__ = "0.3.1"


def get_parser(name, component_settings=None):
    """Instantiate a parser by registered name or dotted class path."""
    from doc_chipper.registry import get_parser as _get_parser

    return _get_parser(name, component_settings)


def extract(document, options=None, progress=None):
    """Run the pipeline for one document and return an :class:`Extraction`.

    ``options`` is a :class:`doc_chipper.options.PipelineOptions` (default:
    route by file type, no enrichers, no thumbnail).
    """
    from doc_chipper.pipeline import extract as _extract

    return _extract(document, options, progress)


__all__ = [
    "Diagnostic",
    "DocumentInput",
    "DocumentEnrichmentError",
    "DocumentParsingError",
    "DocumentThumbnailError",
    "Extraction",
    "FileConversionError",
    "DocChipperError",
    "classify_error",
    "extract",
    "get_parser",
    "__version__",
]
