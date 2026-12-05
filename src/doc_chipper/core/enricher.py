"""Base class for enrichers — chainable transforms over a parsed document.

An enricher accepts a parser's ``OpenContractDocExport`` and returns an
``OpenContractDocExport`` (same type in, same type out), so enrichers compose
in sequence — each receives the previous one's output.

Enrichment is additive and OPTIONAL: the chain runner
(:func:`doc_chipper.pipeline.run_enrichers`) isolates every enricher call and
skips one that raises, so the parser's output is always delivered.

Annotations emitted by an enricher should generally set ``structural=False``:
unlike a parser's deterministic structural output, enricher annotations are
derived heuristically and may be wrong, so consumers should let users edit
them.
"""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from typing import Any, ClassVar

from doc_chipper.core.base_component import PipelineComponentBase
from doc_chipper.core.document import DocumentInput
from doc_chipper.core.file_types import FileTypeEnum
from doc_chipper.types.dicts import OpenContractDocExport
from doc_chipper.utils.logging import redact_sensitive_kwargs

logger = logging.getLogger(__name__)


class BaseEnricher(PipelineComponentBase, ABC):
    """Base class for enrichers. Implement :meth:`_enrich_document_impl`."""

    supported_file_types: ClassVar[list[FileTypeEnum]] = []

    @abstractmethod
    def _enrich_document_impl(
        self,
        document: DocumentInput,
        export_data: OpenContractDocExport,
        **all_kwargs: Any,
    ) -> OpenContractDocExport:
        """Enrich ``export_data`` for ``document``.

        Implementations may mutate and return ``export_data`` or return a new
        dict, but MUST return an ``OpenContractDocExport``.
        """

    def supports(self, document: DocumentInput) -> bool:
        return document.file_type in self.supported_file_types

    def enrich_document(
        self,
        document: DocumentInput,
        export_data: OpenContractDocExport,
        **direct_kwargs: Any,
    ) -> OpenContractDocExport:
        """Enrich a parsed document. Call-time kwargs override settings."""
        merged_kwargs = {**self.get_component_settings(), **direct_kwargs}
        logger.info(
            "Enriching %s with %s (kwargs: %s)",
            document.label,
            self.__class__.__name__,
            redact_sensitive_kwargs(merged_kwargs),
        )
        return self._enrich_document_impl(document, export_data, **merged_kwargs)
