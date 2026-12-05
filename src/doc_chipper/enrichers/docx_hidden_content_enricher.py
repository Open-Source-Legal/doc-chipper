"""Detect content a DOCX hides from its rendered text (G4: flag, never rewrite).

Tracked changes (insertions, deletions, moves), comments and hidden
(``w:vanish``) text can carry material that the parsed ``content`` doesn't
show. The enricher reads the DOCX package itself, so it works with any
parser:

- It reports a ``hidden_content`` diagnostic with counts.
- It adds ``HAS_TRACKED_CHANGES`` / ``HAS_COMMENTS`` / ``HAS_HIDDEN_TEXT`` to
  ``doc_labels``.

Anchoring each change to character offsets needs the Docxodus service to emit
revision spans aligned with its ``content``, which it does not yet do. Until
then the signal is document-level.
"""

from __future__ import annotations

import io
import logging
import zipfile
from collections import Counter
from typing import Any, ClassVar
from xml.etree.ElementTree import ParseError, iterparse

from doc_chipper.core.document import DocumentInput
from doc_chipper.core.enricher import BaseEnricher
from doc_chipper.core.exceptions import DocumentEnrichmentError
from doc_chipper.core.file_types import FileTypeEnum
from doc_chipper.enrichers._flagging import with_annotations
from doc_chipper.types.dicts import OpenContractDocExport

logger = logging.getLogger(__name__)

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
TRACKED = {f"{W}ins": "insertions", f"{W}del": "deletions", f"{W}moveFrom": "moves"}
# Story parts whose markup can hold revisions or hidden runs.
_STORY_PREFIXES = ("word/document", "word/header", "word/footer", "word/footnotes", "word/endnotes")
_COMMENT_PARTS = ("word/comments.xml",)
# Per-part decompressed-size cap (decompression-bomb guard).
MAX_PART_BYTES = 64 * 1024 * 1024
_OFF = {"0", "false", "off"}


class _Capped(io.RawIOBase):
    """A read-only stream that fails once more than ``limit`` bytes were read."""

    def __init__(self, stream: Any, limit: int):
        self._stream, self._left = stream, limit

    def readable(self) -> bool:
        return True

    def readinto(self, buffer) -> int:
        data = self._stream.read(min(len(buffer), self._left + 1))
        if len(data) > self._left:
            raise DocumentEnrichmentError("DOCX part exceeds the size limit", is_transient=False)
        self._left -= len(data)
        buffer[: len(data)] = data
        return len(data)


def scan_docx(data: bytes) -> Counter:
    """Counts of tracked changes, comments and hidden runs in a DOCX package."""
    counts: Counter = Counter()
    with zipfile.ZipFile(io.BytesIO(data)) as package:
        for name in package.namelist():
            is_story = name.startswith(_STORY_PREFIXES) and name.endswith(".xml")
            is_comments = name in _COMMENT_PARTS
            if not (is_story or is_comments):
                continue
            with package.open(name) as raw:
                stream = io.BufferedReader(_Capped(raw, MAX_PART_BYTES))
                for _, element in iterparse(stream, events=("end",)):
                    tag = element.tag
                    if is_story and tag in TRACKED:
                        counts[TRACKED[tag]] += 1
                    elif is_story and tag == f"{W}vanish":
                        # <w:vanish w:val="0"/> switches hiding *off*.
                        if element.get(f"{W}val", "1").lower() not in _OFF:
                            counts["hidden_runs"] += 1
                    elif is_comments and tag == f"{W}comment":
                        counts["comments"] += 1
                    element.clear()
    return counts


class DocxHiddenContentEnricher(BaseEnricher):
    title = "DOCX Hidden Content Detector"
    description = (
        "Flags tracked changes, comments and hidden text in DOCX files that the "
        "parsed text does not show."
    )
    author = "Open Source Legal"
    supported_file_types: ClassVar[list[FileTypeEnum]] = [FileTypeEnum.DOCX]

    def _enrich_document_impl(
        self, document: DocumentInput, export_data: OpenContractDocExport, **all_kwargs
    ) -> OpenContractDocExport:
        try:
            counts = scan_docx(document.data)
        except (zipfile.BadZipFile, ParseError) as e:
            raise DocumentEnrichmentError(
                f"Unreadable DOCX package: {e}", is_transient=False
            ) from e
        labels = []
        tracked = counts["insertions"] + counts["deletions"] + counts["moves"]
        if tracked:
            labels.append("HAS_TRACKED_CHANGES")
        if counts["comments"]:
            labels.append("HAS_COMMENTS")
        if counts["hidden_runs"]:
            labels.append("HAS_HIDDEN_TEXT")
        if labels:
            summary = ", ".join(f"{counts[k]} {k.replace('_', ' ')}" for k in sorted(counts))
            self.report("hidden_content", f"DOCX contains {summary}")
        logger.info("DocxHiddenContentEnricher: %s", dict(counts) or "nothing hidden")
        return with_annotations(export_data, [], doc_labels=labels)
