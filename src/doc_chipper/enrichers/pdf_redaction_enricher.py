"""Detect leaky redactions in PDFs (G4: flag, never rewrite).

A redaction is leaky when the text it was meant to remove is still in the
file:

- a dark filled box drawn over text that remains extractable, or
- a ``/Redact`` annotation that was marked but never applied.

For each one the enricher reports a ``leaky_redaction`` diagnostic, which
carries the page and a character count, never the text. It also annotates
the PAWLs tokens under the box as ``LEAKY_REDACTION``, so a consumer can
withhold them.

Text drawn in a light colour on top of a box (a white "REDACTED" label) is not
a leak.
"""

from __future__ import annotations

import io
import logging
from dataclasses import dataclass, field
from typing import Any, ClassVar, Optional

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
from doc_chipper.types.dicts import OpenContractDocExport

logger = logging.getLogger(__name__)

LEAKY_REDACTION_LABEL = "LEAKY_REDACTION"
_MIN_BOX_WIDTH = 8.0
_MIN_BOX_HEIGHT = 5.0

# (top, left, right, bottom) in PDF points, top-left origin.
Box = tuple[float, float, float, float]


def _is_dark(color: Any, threshold: float) -> bool:
    """Whether a pdfplumber colour is dark enough to hide text."""
    if color is None:
        return True  # the PDF default fill colour is black
    if isinstance(color, (int, float)):
        color = (color,)
    if not isinstance(color, (list, tuple)) or not all(isinstance(c, (int, float)) for c in color):
        return False  # patterns and named colour spaces: unknown, assume visible
    if len(color) == 1:
        return color[0] <= threshold
    if len(color) == 3:
        return max(color) <= threshold
    if len(color) == 4:  # CMYK
        return color[3] >= 1 - threshold or min(color[:3]) >= 1 - threshold
    return False


def _inside(x: float, y: float, box: Box, tolerance: float = 0.5) -> bool:
    top, left, right, bottom = box
    return left - tolerance <= x <= right + tolerance and top - tolerance <= y <= bottom + tolerance


def _dark_boxes(page: Any, threshold: float) -> list[Box]:
    boxes = []
    for rect in page.rects:
        if not rect.get("fill") or not _is_dark(rect.get("non_stroking_color"), threshold):
            continue
        width, height = rect["x1"] - rect["x0"], rect["bottom"] - rect["top"]
        if width >= _MIN_BOX_WIDTH and height >= _MIN_BOX_HEIGHT:
            boxes.append((rect["top"], rect["x0"], rect["x1"], rect["bottom"]))
    return boxes


def _redact_annotations(page: Any) -> list[Box]:
    boxes = []
    for annot in page.annots or []:
        data = annot.get("data") or {}
        subtype = data.get("Subtype")
        name = getattr(subtype, "name", subtype)
        if isinstance(name, bytes):
            name = name.decode("latin-1")
        if str(name).lstrip("/") == "Redact":
            boxes.append((annot["top"], annot["x0"], annot["x1"], annot["bottom"]))
    return boxes


def _hidden_chars(page: Any, box: Box, threshold: float) -> int:
    count = 0
    for char in page.chars:
        if not char.get("text", "").strip():
            continue
        x = (char["x0"] + char["x1"]) / 2
        y = (char["top"] + char["bottom"]) / 2
        if not _inside(x, y, box):
            continue
        # A light-coloured label drawn on the box is meant to be seen.
        if not _is_dark(char.get("non_stroking_color"), 1 - threshold):
            continue
        count += 1
    return count


class PdfRedactionEnricher(BaseEnricher):
    title = "Leaky Redaction Detector"
    description = (
        "Flags redaction boxes and unapplied /Redact annotations that still have "
        "extractable text underneath."
    )
    author = "Open Source Legal"
    dependencies = ["pdfplumber"]
    supported_file_types: ClassVar[list[FileTypeEnum]] = [FileTypeEnum.PDF]

    @dataclass
    class Settings:
        darkness_threshold: float = field(
            default=0.25,
            metadata={
                "pipeline_setting": PipelineSetting(
                    setting_type=SettingType.OPTIONAL,
                    description=(
                        "Fill colours at or below this lightness (0 = black, 1 = white) "
                        "count as redaction boxes"
                    ),
                    env_var="DOC_CHIPPER_REDACTION_DARKNESS_THRESHOLD",
                )
            },
        )

    def _enrich_document_impl(
        self, document: DocumentInput, export_data: OpenContractDocExport, **all_kwargs
    ) -> OpenContractDocExport:
        import pdfplumber

        threshold = float(all_kwargs.get("darkness_threshold", self.settings.darkness_threshold))
        pawls = {index: (info, tokens) for index, info, tokens in pdf_pages(export_data)}
        new_id = IdAllocator("enr_redact_", export_data)
        annotations = []
        leaks = 0
        with pdfplumber.open(io.BytesIO(document.data)) as pdf:
            for page_index, page in enumerate(pdf.pages):
                candidates = [("box", b) for b in _dark_boxes(page, threshold)] + [
                    ("annotation", b) for b in _redact_annotations(page)
                ]
                for kind, box in candidates:
                    hidden = _hidden_chars(page, box, threshold)
                    if not hidden:
                        continue
                    leaks += 1
                    what = (
                        "Redaction box covers"
                        if kind == "box"
                        else "Unapplied /Redact annotation covers"
                    )
                    self.report(
                        "leaky_redaction",
                        f"{what} {hidden} extractable character(s)",
                        page=page_index,
                    )
                    annotation = self._annotate(
                        new_id, pawls.get(page_index), page, page_index, box
                    )
                    if annotation is not None:
                        annotations.append(annotation)
        logger.info("PdfRedactionEnricher: %d leaky redaction(s)", leaks)
        return with_annotations(export_data, annotations)

    @staticmethod
    def _annotate(
        new_id: IdAllocator,
        pawls_page: Optional[tuple[dict, list]],
        page: Any,
        page_index: int,
        box: Box,
    ):
        if pawls_page is None:
            return None
        info, tokens = pawls_page
        scale_x = float(info.get("width") or page.width) / float(page.width)
        scale_y = float(info.get("height") or page.height) / float(page.height)
        top, left, right, bottom = box
        scaled: Box = (top * scale_y, left * scale_x, right * scale_x, bottom * scale_y)
        covered = [
            i
            for i in text_token_indices(tokens)
            if _inside(
                float(tokens[i]["x"]) + float(tokens[i]["width"]) / 2,
                float(tokens[i]["y"]) + float(tokens[i]["height"]) / 2,
                scaled,
            )
        ]
        if not covered:
            return None
        return token_annotation(new_id(), LEAKY_REDACTION_LABEL, page_index, tokens, covered)
