"""Stateless extractor front end (``gremlins extractor``).

A long-lived worker process that an embedder drives over stdio or a Unix
socket: bytes in, an extraction out, nothing persisted. See
:mod:`gremlins.extractor.server` for the request semantics,
:mod:`gremlins.extractor.protocol` for the framing and
:class:`gremlins.extractor.client.ExtractorClient` for a Python caller.

Only core and the standard library are imported here; this package must not
depend on ``gremlins.service``. Importing it stays cheap and side-effect free
because ``python -m gremlins.extractor`` imports it before redirecting stdout.
"""

from gremlins.extractor.client import ExtractorClient, ExtractorError, ExtractResult
from gremlins.extractor.protocol import PROTOCOL_VERSION, Frame, Part, ProtocolError

__all__ = [
    "PROTOCOL_VERSION",
    "ExtractResult",
    "ExtractorClient",
    "ExtractorError",
    "Frame",
    "Part",
    "ProtocolError",
]
