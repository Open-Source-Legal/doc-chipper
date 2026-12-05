"""Flag words hyphenated across line breaks (G7: flag, never rewrite).

"agree-" at the end of one line followed by "ment" at the start of the next
is annotated as one ``HYPHENATED_WORD``. The annotation covers both pieces,
and its ``long_description`` holds the joined word ("agreement").

- ``content`` and the tokens keep the hyphen and the line break.
- PDFs: pairs are found in token order, where the next token starts a new
  line to the left of the hyphenated one. Breaks across pages are not joined.
- Text-like formats: pairs are found in ``content`` (``"agree-\\nment"``) and
  annotated as character spans.
- The continuation must start in lower case, so "Smith-\\nJones" and
  "pre-\\n2020" are left alone.
"""

from __future__ import annotations

import itertools
import logging
import re
from typing import ClassVar

from doc_chipper.core.document import DocumentInput
from doc_chipper.core.enricher import BaseEnricher
from doc_chipper.core.file_types import FileTypeEnum
from doc_chipper.enrichers._flagging import (
    IdAllocator,
    pdf_pages,
    span_annotation,
    text_token_indices,
    token_annotation,
    with_annotations,
)
from doc_chipper.types.dicts import OpenContractDocExport, PawlsTokenPythonType

logger = logging.getLogger(__name__)

HYPHENATED_LABEL = "HYPHENATED_WORD"
_HYPHENS = ("-", "­", "‐")  # hyphen-minus, soft hyphen, hyphen
# word, hyphen, optional spaces, newline, optional spaces, lower-case word
_TEXT_BREAK = re.compile(r"([^\W\d_]+)[-­‐][ \t]*\r?\n[ \t]*([^\W\d_]+)")
_MAX_LINE_GAP_HEIGHTS = 2.5


def _strip_hyphen(text: str) -> str:
    return text[:-1] if text.endswith(_HYPHENS) else text


def _breaks_line(a: PawlsTokenPythonType, b: PawlsTokenPythonType) -> bool:
    """Whether ``b`` starts the visual line after ``a``'s."""
    a_x, a_y, a_h = float(a["x"]), float(a["y"]), float(a["height"])
    b_x, b_y = float(b["x"]), float(b["y"])
    below = b_y - a_y
    return b_x < a_x and 0.5 * a_h < below <= _MAX_LINE_GAP_HEIGHTS * max(a_h, 1.0)


def _pdf_pairs(tokens: list[PawlsTokenPythonType]) -> list[tuple[int, int, str]]:
    indices = text_token_indices(tokens)
    pairs = []
    for i, j in itertools.pairwise(indices):
        head, tail = tokens[i]["text"], tokens[j]["text"]
        stem = _strip_hyphen(head)
        if (
            stem != head
            and stem
            and stem[-1].isalpha()
            and tail[:1].isalpha()
            and tail[:1].islower()
            and _breaks_line(tokens[i], tokens[j])
        ):
            pairs.append((i, j, stem + tail))
    return pairs


class HyphenationEnricher(BaseEnricher):
    title = "Line-break Hyphenation Flagger"
    description = (
        "Annotates words split by a hyphen at a line break, carrying the joined word, "
        "without changing the text."
    )
    author = "Open Source Legal"
    supported_file_types: ClassVar[list[FileTypeEnum]] = [
        FileTypeEnum.PDF,
        FileTypeEnum.TXT,
        FileTypeEnum.MD,
        FileTypeEnum.DOCX,
    ]

    def _enrich_document_impl(
        self, document: DocumentInput, export_data: OpenContractDocExport, **all_kwargs
    ) -> OpenContractDocExport:
        new_id = IdAllocator("enr_hyph_", export_data)
        annotations = []
        pages = pdf_pages(export_data)
        if any(tokens for _, _, tokens in pages):
            for page_index, _, tokens in pages:
                for i, j, joined in _pdf_pairs(tokens):
                    annotations.append(
                        token_annotation(
                            new_id(),
                            HYPHENATED_LABEL,
                            page_index,
                            tokens,
                            [i, j],
                            long_description=joined,
                        )
                    )
        else:
            content = export_data.get("content") or ""
            for match in _TEXT_BREAK.finditer(content):
                if not match.group(2)[:1].islower():
                    continue
                annotations.append(
                    span_annotation(
                        new_id(),
                        HYPHENATED_LABEL,
                        content,
                        match.start(),
                        match.end(),
                        long_description=match.group(1) + match.group(2),
                    )
                )
        logger.info("HyphenationEnricher: %d hyphenated word(s)", len(annotations))
        return with_annotations(export_data, annotations)
