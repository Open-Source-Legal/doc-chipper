"""Flag the document language and foreign-language passages (G7: flag, never rewrite).

Detection is dependency-free: each block is scored against stop-word profiles
for English, French, German, Spanish, Italian, Portuguese and Dutch.

- A block is a page for PDFs, and a paragraph for text-like formats.
- A block is classified only when it has enough words and one language
  clearly beats the runner-up. Otherwise it stays undetermined.
- The dominant language is added to ``doc_labels`` as ``LANGUAGE_<CODE>``,
  for example ``LANGUAGE_EN``.
- Blocks confidently in another language are annotated ``LANGUAGE_<CODE>``
  (for example a French clause in an English contract). They are marked
  structural and anchored to the page's tokens or the paragraph's span.
- ``content`` is never changed.
"""

from __future__ import annotations

import logging
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import ClassVar, Optional

from doc_chipper.core.document import DocumentInput
from doc_chipper.core.enricher import BaseEnricher
from doc_chipper.core.file_types import FileTypeEnum
from doc_chipper.core.settings_schema import PipelineSetting, SettingType
from doc_chipper.enrichers._flagging import (
    IdAllocator,
    pdf_pages,
    span_annotation,
    text_token_indices,
    token_annotation,
    with_annotations,
)
from doc_chipper.types.dicts import OpenContractDocExport

logger = logging.getLogger(__name__)

LABEL_PREFIX = "LANGUAGE_"
# Frequent function words, chosen to overlap little between languages.
STOPWORDS: dict[str, frozenset[str]] = {
    "en": frozenset(
        "the and of to in is that for with as be by this shall on are or which from at "
        "any such not have has will its".split()
    ),
    "fr": frozenset(
        "le la les des du et est une dans pour que qui sur par au aux ce cette sont ne pas "
        "avec être ou".split()
    ),
    "de": frozenset(
        "der die das und ist nicht mit den dem des ein eine sich auf für von zu im wird "
        "werden oder auch".split()
    ),
    "es": frozenset(
        "el los las del y es una por con para que se su al lo como más este esta son o "
        "sus entre".split()
    ),
    "it": frozenset(
        "il di che è della del per una sono gli le con non nel alla dei questo essere o "
        "anche delle".split()
    ),
    "pt": frozenset(
        "o os as do da dos das que em um uma para com não por se ao na no é ou mais".split()
    ),
    "nl": frozenset(
        "de het een van en is dat op te zijn met voor niet aan door die worden bij ook "
        "als of".split()
    ),
}
_WORD = re.compile(r"[^\W\d_]+(?:'[^\W\d_]+)?")
_PARAGRAPH_BREAK = re.compile(r"\n\s*\n")


def detect_language(text: str, min_words: int = 12, margin: float = 1.5) -> Optional[str]:
    """ISO 639-1 code of ``text``'s language, or None when unsure."""
    words = [w.lower() for w in _WORD.findall(text)]
    if len(words) < min_words:
        return None
    scores = Counter()
    for word in words:
        for code, stopwords in STOPWORDS.items():
            if word in stopwords:
                scores[code] += 1
    ranked = scores.most_common(2)
    if not ranked:
        return None
    best_code, best = ranked[0]
    runner_up = ranked[1][1] if len(ranked) > 1 else 0
    # Enough evidence, and clearly ahead of the runner-up.
    if best < max(3, 0.1 * len(words)) or best < margin * runner_up:
        return None
    return best_code


def _paragraphs(content: str) -> list[tuple[int, int]]:
    spans, start = [], 0
    for match in _PARAGRAPH_BREAK.finditer(content):
        spans.append((start, match.start()))
        start = match.end()
    spans.append((start, len(content)))
    result = []
    for s, e in spans:
        text = content[s:e]
        lead = len(text) - len(text.lstrip())
        trail = len(text) - len(text.rstrip())
        if e - trail > s + lead:
            result.append((s + lead, e - trail))
    return result


class LanguageEnricher(BaseEnricher):
    title = "Language Flagger"
    description = (
        "Labels the document's dominant language and annotates passages in other "
        "languages, without changing the text."
    )
    author = "Open Source Legal"
    supported_file_types: ClassVar[list[FileTypeEnum]] = [
        FileTypeEnum.PDF,
        FileTypeEnum.TXT,
        FileTypeEnum.MD,
        FileTypeEnum.DOCX,
    ]

    @dataclass
    class Settings:
        min_words: int = field(
            default=12,
            metadata={
                "pipeline_setting": PipelineSetting(
                    setting_type=SettingType.OPTIONAL,
                    description="Blocks with fewer words are not classified",
                    env_var="DOC_CHIPPER_LANGUAGE_MIN_WORDS",
                )
            },
        )

    def _enrich_document_impl(
        self, document: DocumentInput, export_data: OpenContractDocExport, **all_kwargs
    ) -> OpenContractDocExport:
        min_words = int(all_kwargs.get("min_words", 12))
        content = export_data.get("content") or ""
        pages = [p for p in pdf_pages(export_data) if text_token_indices(p[2])]

        # (language, weight, annotate(label) -> annotation)
        blocks = []
        new_id = IdAllocator("enr_lang_", export_data)
        if pages:
            for page_index, _, tokens in pages:
                indices = text_token_indices(tokens)
                text = " ".join(tokens[i]["text"] for i in indices)
                blocks.append(
                    (
                        detect_language(text, min_words),
                        len(indices),
                        lambda label, p=page_index, t=tokens, ix=indices: token_annotation(
                            new_id(), label, p, t, ix
                        ),
                    )
                )
        else:
            for start, end in _paragraphs(content):
                blocks.append(
                    (
                        detect_language(content[start:end], min_words),
                        end - start,
                        lambda label, s=start, e=end: span_annotation(
                            new_id(), label, content, s, e
                        ),
                    )
                )

        weights: Counter = Counter()
        for language, weight, _ in blocks:
            if language:
                weights[language] += weight
        if not weights:
            return export_data
        dominant = weights.most_common(1)[0][0]
        annotations = [
            annotate(f"{LABEL_PREFIX}{language.upper()}")
            for language, _, annotate in blocks
            if language and language != dominant
        ]
        logger.info(
            "LanguageEnricher: dominant language %s, %d other-language block(s)",
            dominant,
            len(annotations),
        )
        return with_annotations(
            export_data, annotations, doc_labels=[f"{LABEL_PREFIX}{dominant.upper()}"]
        )
