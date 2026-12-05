"""Flag running headers and footers in PDFs (G7: flag, never rewrite).

A line in a page's top or bottom margin whose text recurs on enough pages is
a running header or footer (a title, a confidentiality legend, a page
number). Each occurrence is annotated ``REPEATED_HEADER`` or
``REPEATED_FOOTER``. The annotations are structural and anchored to the
line's PAWLs tokens.

- ``content`` and the tokens are left untouched.
- Page-number lines match with digits ignored, so "Page 3 of 10" and
  "Page 4 of 10" count as the same footer. Other lines must match exactly,
  so numbered headings on successive pages are not flagged.
"""

from __future__ import annotations

import logging
import math
import re
from collections import defaultdict
from dataclasses import dataclass, field
from typing import ClassVar

from doc_chipper.core.document import DocumentInput
from doc_chipper.core.enricher import BaseEnricher
from doc_chipper.core.file_types import FileTypeEnum
from doc_chipper.core.settings_schema import PipelineSetting, SettingType
from doc_chipper.enrichers._flagging import (
    IdAllocator,
    pdf_pages,
    text_token_indices,
    token_annotation,
    with_annotations,
)
from doc_chipper.types.dicts import OpenContractDocExport, PawlsTokenPythonType

logger = logging.getLogger(__name__)

HEADER_LABEL = "REPEATED_HEADER"
FOOTER_LABEL = "REPEATED_FOOTER"
_DIGITS = re.compile(r"\d+")
_SPACE = re.compile(r"\s+")
_PAGE_NUMBER = re.compile(r"(?:page|p\.|pg\.?)?\s*[-–—]?\s*#\s*[-–—]?\s*(?:(?:of|/)\s*#)?")


def group_lines(tokens: list[PawlsTokenPythonType], indices: list[int]) -> list[list[int]]:
    """Group token indices into visual lines (top to bottom, left to right)."""

    def center(i: int) -> float:
        return float(tokens[i]["y"]) + float(tokens[i]["height"]) / 2

    lines: list[list[int]] = []
    line_center = line_height = 0.0
    for i in sorted(indices, key=lambda i: (center(i), float(tokens[i]["x"]))):
        height = float(tokens[i]["height"])
        if lines and abs(center(i) - line_center) <= 0.5 * max(height, line_height):
            lines[-1].append(i)
            line_height = max(line_height, height)
        else:
            lines.append([i])
            line_center, line_height = center(i), height
    return [sorted(line, key=lambda i: float(tokens[i]["x"])) for line in lines]


def _signature(tokens: list[PawlsTokenPythonType], line: list[int]) -> str:
    """What must match across pages for a line to count as repeated.

    Digits are ignored only in page-number-like lines ("Page 3 of 10",
    "- 4 -", "12"). Elsewhere the text must match exactly, so numbered
    headings ("ARTICLE 1", "ARTICLE 2" at the top of successive pages) are
    not mistaken for a running header.
    """
    text = _SPACE.sub(" ", " ".join(tokens[i]["text"] for i in line).lower()).strip()
    normalised = _DIGITS.sub("#", text)
    return normalised if _PAGE_NUMBER.fullmatch(normalised) else text


class RepeatedHeaderFooterEnricher(BaseEnricher):
    title = "Repeated Header/Footer Flagger"
    description = (
        "Annotates running headers and footers (lines repeated in the page margins) "
        "without removing them from the text."
    )
    author = "Open Source Legal"
    supported_file_types: ClassVar[list[FileTypeEnum]] = [FileTypeEnum.PDF]

    @dataclass
    class Settings:
        margin_fraction: float = field(
            default=0.1,
            metadata={
                "pipeline_setting": PipelineSetting(
                    setting_type=SettingType.OPTIONAL,
                    description="Height of the top/bottom margin bands, as a fraction of the page",
                    env_var="DOC_CHIPPER_HEADER_FOOTER_MARGIN_FRACTION",
                )
            },
        )
        min_page_fraction: float = field(
            default=0.5,
            metadata={
                "pipeline_setting": PipelineSetting(
                    setting_type=SettingType.OPTIONAL,
                    description="Fraction of pages a margin line must appear on to be flagged",
                    env_var="DOC_CHIPPER_HEADER_FOOTER_MIN_PAGE_FRACTION",
                )
            },
        )
        min_pages: int = field(
            default=3,
            metadata={
                "pipeline_setting": PipelineSetting(
                    setting_type=SettingType.OPTIONAL,
                    description="Documents with fewer pages are left unflagged",
                    env_var="DOC_CHIPPER_HEADER_FOOTER_MIN_PAGES",
                )
            },
        )

    def _enrich_document_impl(
        self, document: DocumentInput, export_data: OpenContractDocExport, **all_kwargs
    ) -> OpenContractDocExport:
        margin = float(all_kwargs.get("margin_fraction", 0.1))
        min_fraction = float(all_kwargs.get("min_page_fraction", 0.5))
        min_pages = int(all_kwargs.get("min_pages", 3))

        pages = [p for p in pdf_pages(export_data) if text_token_indices(p[2])]
        if len(pages) < min_pages:
            return export_data
        threshold = max(2, math.ceil(min_fraction * len(pages)))

        # (zone, signature) -> [(page_index, tokens, line)]
        occurrences: dict[tuple[str, str], list] = defaultdict(list)
        for page_index, info, tokens in pages:
            height = float(info.get("height") or 0)
            if height <= 0:
                continue
            seen: set[tuple[str, str]] = set()
            for line in group_lines(tokens, text_token_indices(tokens)):
                top = min(float(tokens[i]["y"]) for i in line)
                bottom = max(float(tokens[i]["y"]) + float(tokens[i]["height"]) for i in line)
                if bottom <= margin * height:
                    zone = HEADER_LABEL
                elif top >= (1 - margin) * height:
                    zone = FOOTER_LABEL
                else:
                    continue
                key = (zone, _signature(tokens, line))
                if not key[1] or key in seen:
                    continue
                seen.add(key)
                occurrences[key].append((page_index, tokens, line))

        new_id = IdAllocator("enr_hf_", export_data)
        annotations = [
            token_annotation(new_id(), zone, page_index, tokens, line)
            for (zone, _), found in occurrences.items()
            if len(found) >= threshold
            for page_index, tokens, line in found
        ]
        logger.info(
            "RepeatedHeaderFooterEnricher: %d annotation(s) over %d page(s)",
            len(annotations),
            len(pages),
        )
        return with_annotations(export_data, annotations)
