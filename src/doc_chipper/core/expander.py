"""Expanders: container documents in, a record and child documents out (G3).

Some documents are containers: an email with attachments, or a ZIP archive.
An expander opens one and returns an :class:`Expansion`:

- ``record``: JSON-serializable metadata about the container, such as email
  headers or an archive listing.
- ``children``: the contained documents, as :class:`DocumentInput`.
- ``body``: optionally, the container's own readable content, such as an
  email's text. The pipeline parses it as the container's export.

The pipeline does not recurse. It returns the children on
``Extraction.children``, and the caller extracts each one (possibly
expanding again) under its own limits. That keeps depth, fan-out and
per-child policy in the embedder's hands.

Expanders must bound what they read, because containers are an easy
decompression bomb. Honour ``max_children`` and ``max_total_bytes``, and
report skipped members with :meth:`report`.
"""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, ClassVar, Optional

from doc_chipper.core.base_component import PipelineComponentBase
from doc_chipper.core.document import DocumentInput

logger = logging.getLogger(__name__)


@dataclass
class Expansion:
    record: dict[str, Any] = field(default_factory=dict)
    children: list[DocumentInput] = field(default_factory=list)
    body: Optional[DocumentInput] = None


class BaseExpander(PipelineComponentBase, ABC):
    """Base class for expanders. Implement :meth:`_expand_impl`."""

    # MIME types (lower case) and extensions (no dot) this expander opens.
    supported_mime_types: ClassVar[list[str]] = []
    supported_extensions: ClassVar[list[str]] = []

    def can_expand(self, document: DocumentInput) -> bool:
        mime = (document.mime_type or "").split(";")[0].strip().lower()
        extension = document.filename.rsplit(".", 1)[-1].lower() if "." in document.filename else ""
        return mime in self.supported_mime_types or extension in self.supported_extensions

    @abstractmethod
    def _expand_impl(self, document: DocumentInput, **all_kwargs: Any) -> Expansion:
        """Open ``document`` and return its record, children and optional body."""

    def expand(self, document: DocumentInput, **direct_kwargs: Any) -> Expansion:
        """Expand a container document. Call-time kwargs override settings."""
        merged = {**self.get_component_settings(), **direct_kwargs}
        logger.info("Expanding %s with %s", document.label, self.__class__.__name__)
        return self._expand_impl(document, **merged)
