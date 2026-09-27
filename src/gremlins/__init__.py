"""Gremlins: stateless document parsing.

Library use::

    from gremlins import DocumentInput, get_parser

    parser = get_parser("text")
    export = parser.parse_document(DocumentInput.from_path("contract.txt"))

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

__version__ = "0.1.0"

__all__ = [
    "DocumentInput",
    "DocumentEnrichmentError",
    "DocumentParsingError",
    "DocumentThumbnailError",
    "FileConversionError",
    "GremlinsError",
    "__version__",
]
