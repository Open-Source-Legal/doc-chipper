"""Stateless extractor front end (``doc-chipper extractor``).

A long-lived worker process that an embedder drives over stdio or a Unix
socket: bytes in, an extraction out, nothing persisted. See
:mod:`doc_chipper.extractor.server` for the request semantics,
:mod:`doc_chipper.extractor.protocol` for the framing and
:class:`doc_chipper.extractor.client.ExtractorClient` for a Python caller.

Only core and the standard library are imported here; this package must not
depend on ``doc_chipper.service``. Importing it stays cheap and side-effect free
because ``python -m doc_chipper.extractor`` imports it before redirecting stdout.
"""

from doc_chipper.extractor.client import ExtractorClient, ExtractorError, ExtractResult
from doc_chipper.extractor.protocol import PROTOCOL_VERSION, Frame, Part, ProtocolError

__all__ = [
    "PROTOCOL_VERSION",
    "ExtractResult",
    "ExtractorClient",
    "ExtractorError",
    "Frame",
    "Part",
    "ProtocolError",
]
