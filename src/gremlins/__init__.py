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


def get_parser(name, component_settings=None):
    """Instantiate a parser by registered name or dotted class path."""
    from gremlins.registry import get_parser as _get_parser

    return _get_parser(name, component_settings)


__all__ = [
    "DocumentInput",
    "DocumentEnrichmentError",
    "DocumentParsingError",
    "DocumentThumbnailError",
    "FileConversionError",
    "GremlinsError",
    "get_parser",
    "__version__",
]
