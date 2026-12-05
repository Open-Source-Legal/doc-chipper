"""Helpers for flag-not-rewrite enrichers (G7).

These enrichers never change ``content`` or the PAWLs tokens. They describe
what they found as extra structural annotations, so a consumer can hide a
running header or read a hyphenated word whole without losing the original
text or its offsets.
"""

from __future__ import annotations

from collections.abc import Iterable
from copy import copy
from typing import Any, Optional

from doc_chipper.constants import SPAN_LABEL, TOKEN_LABEL
from doc_chipper.types.dicts import (
    OpenContractDocExport,
    OpenContractsAnnotationPythonType,
    OpenContractsSinglePageAnnotationType,
    PawlsTokenPythonType,
    TextSpanData,
)
from doc_chipper.utils.pdf_token_matching import union_bounds


class IdAllocator:
    """Annotation ids that cannot collide with ids already in the export."""

    def __init__(self, prefix: str, export: OpenContractDocExport):
        self.prefix = prefix
        self._taken = {str(a.get("id")) for a in export.get("labelled_text") or []}
        self._next = 0

    def __call__(self) -> str:
        while True:
            candidate = f"{self.prefix}{self._next}"
            self._next += 1
            if candidate not in self._taken:
                self._taken.add(candidate)
                return candidate


def text_token_indices(tokens: list[PawlsTokenPythonType]) -> list[int]:
    return [
        i
        for i, tok in enumerate(tokens)
        if not tok.get("is_image") and (tok.get("text") or "").strip()
    ]


def token_annotation(
    ann_id: str,
    label: str,
    page_index: int,
    page_tokens: list[PawlsTokenPythonType],
    indices: list[int],
    *,
    long_description: Optional[str] = None,
) -> OpenContractsAnnotationPythonType:
    raw_text = " ".join(page_tokens[i]["text"] for i in indices)
    single_page: OpenContractsSinglePageAnnotationType = {
        "bounds": union_bounds(page_tokens, indices),
        "tokensJsons": [{"pageIndex": page_index, "tokenIndex": i} for i in indices],
        "rawText": raw_text,
    }
    annotation: OpenContractsAnnotationPythonType = {
        "id": ann_id,
        "annotationLabel": label,
        "rawText": raw_text,
        "page": page_index,
        "annotation_json": {str(page_index): single_page},
        "parent_id": None,
        "annotation_type": TOKEN_LABEL,
        "structural": True,
        "content_modalities": ["TEXT"],
    }
    if long_description is not None:
        annotation["long_description"] = long_description
    return annotation


def span_annotation(
    ann_id: str,
    label: str,
    content: str,
    start: int,
    end: int,
    *,
    long_description: Optional[str] = None,
) -> OpenContractsAnnotationPythonType:
    span: TextSpanData = {"start": start, "end": end, "text": content[start:end]}
    annotation: OpenContractsAnnotationPythonType = {
        "id": ann_id,
        "annotationLabel": label,
        "rawText": content[start:end],
        "page": 1,
        "annotation_json": span,
        "parent_id": None,
        "annotation_type": SPAN_LABEL,
        "structural": True,
        "content_modalities": ["TEXT"],
    }
    if long_description is not None:
        annotation["long_description"] = long_description
    return annotation


def with_annotations(
    export: OpenContractDocExport,
    annotations: Iterable[OpenContractsAnnotationPythonType],
    doc_labels: Iterable[str] = (),
) -> OpenContractDocExport:
    """A shallow copy of ``export`` with annotations (and doc labels) appended."""
    new_annotations = list(annotations)
    new_labels = [label for label in doc_labels if label not in (export.get("doc_labels") or [])]
    if not new_annotations and not new_labels:
        return export
    result: dict[str, Any] = copy(dict(export))
    result["labelled_text"] = list(export.get("labelled_text") or []) + new_annotations
    if new_labels:
        result["doc_labels"] = list(export.get("doc_labels") or []) + new_labels
    return result  # type: ignore[return-value]


def pdf_pages(export: OpenContractDocExport) -> list[tuple[int, dict, list]]:
    """``(page_index, page_info, tokens)`` for each v1 PAWLs page."""
    pages = export.get("pawls_file_content")
    if not isinstance(pages, list):
        return []
    result = []
    for position, page in enumerate(pages):
        if not isinstance(page, dict):
            continue
        info = page.get("page") if isinstance(page.get("page"), dict) else {}
        index = info.get("index", position)
        result.append((int(index), info, list(page.get("tokens") or [])))
    return result
