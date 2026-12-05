"""Stampers: mark an exported file so a leaked copy can be traced (#2).

A stamper embeds a caller-supplied **token** in a file and reads it back:

- ``stamp(document, token, **options)`` returns a new :class:`DocumentInput`
  carrying the stamped bytes.
- ``read(document)`` returns the embedded token, or None.

The token is opaque. The caller creates and signs it (for a DMS: export id,
recipient, time), and Doc Chipper never holds the key or interprets the token. It
only embeds and extracts it, so a stamper running in a sandbox cannot forge a
stamp. Tokens are printable ASCII (base64url, JWS and hex all qualify) up to
:data:`MAX_TOKEN_LENGTH` characters, which every format can hold verbatim.

Rules for implementations:

- **Never change content.** Text, token positions and structure must stay
  the same, so a stamped copy still lines up with the export parsed from the
  original. Marks go in metadata, or in annotations for visible marks.
- **Deterministic.** The same bytes, token and options give the same output:
  no timestamps, no random ids.
- **Idempotent.** Stamping a stamped file replaces the previous stamp.
- **Never log the token.** It identifies the recipient.
"""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from typing import Any, ClassVar, Optional

from doc_chipper.core.base_component import PipelineComponentBase
from doc_chipper.core.document import DocumentInput
from doc_chipper.core.exceptions import DocChipperError

logger = logging.getLogger(__name__)

MAX_TOKEN_LENGTH = 4096
# Namespace for the XMP property (PDF, JPEG) and the DOCX custom XML part.
STAMP_NAMESPACE = "https://github.com/Open-Source-Legal/doc-chipper/ns/stamp/1.0/"
# Name of the key-value field (PDF Info, PNG text chunk, DOCX custom property).
STAMP_KEY = "DocChipperStamp"
VISIBLE_MARKS = ("", "banner", "diagonal")


class DocumentStampError(DocChipperError):
    """Raised when a document cannot be stamped or its stamp cannot be read."""


def validate_token(token: Any) -> str:
    """Return ``token`` if it is a usable stamp token, else raise.

    Raises:
        DocumentStampError: Permanent; the token is the caller's mistake.
    """
    if not isinstance(token, str) or not token:
        raise DocumentStampError("Stamp token must be a non-empty string", is_transient=False)
    if len(token) > MAX_TOKEN_LENGTH:
        raise DocumentStampError(
            f"Stamp token is longer than {MAX_TOKEN_LENGTH} characters", is_transient=False
        )
    if not all(" " <= ch <= "~" for ch in token):
        raise DocumentStampError("Stamp token must be printable ASCII", is_transient=False)
    return token


class BaseStamper(PipelineComponentBase, ABC):
    """Base class for stampers. Implement :meth:`_stamp_impl` and :meth:`_read_impl`."""

    # MIME types (lower case) this stamper handles.
    supported_mime_types: ClassVar[list[str]] = []

    def supports(self, document: DocumentInput) -> bool:
        return document.mime_type in self.supported_mime_types

    @abstractmethod
    def _stamp_impl(self, document: DocumentInput, token: str, **all_kwargs: Any) -> bytes:
        """Return ``document``'s bytes with ``token`` embedded."""

    @abstractmethod
    def _read_impl(self, document: DocumentInput) -> Optional[str]:
        """Return the token embedded in ``document``, or None."""

    def stamp(self, document: DocumentInput, token: str, **options: Any) -> DocumentInput:
        """Stamp ``document`` with ``token``. Call-time options override settings."""
        validate_token(token)
        merged = {**self.get_component_settings(), **options}
        visible = merged.get("visible_mark") or ""
        for name, kind in (("visible_mark", str), ("visible_text", str), ("invisible_text", bool)):
            if merged.get(name) is not None and not isinstance(merged[name], kind):
                raise DocumentStampError(f"{name} must be a {kind.__name__}", is_transient=False)
        if visible not in VISIBLE_MARKS:
            raise DocumentStampError(
                f"visible_mark must be one of {VISIBLE_MARKS}", is_transient=False
            )
        if visible and "visible_mark" not in self.get_settings_schema():
            raise DocumentStampError(
                f"{self.__class__.__name__} does not draw visible marks",
                is_transient=False,
                code="unsupported",
            )
        if visible and not merged.get("visible_text"):
            raise DocumentStampError("visible_mark needs visible_text", is_transient=False)
        logger.info("Stamping %s with %s", document.label, self.__class__.__name__)
        data = self._stamp_impl(document, token, **merged)
        return document.with_data(data, filename=document.filename, mime_type=document.mime_type)

    def read(self, document: DocumentInput) -> Optional[str]:
        """The token stamped into ``document``, or None if it carries none."""
        return self._read_impl(document)
