"""Abstract parser: document bytes in, ``OpenContractDocExport`` out.

The export format is byte-for-byte the one OpenContracts imports
(``doc_chipper.types.dicts.OpenContractDocExport``): extracted text, PAWLs
page/token layers, structural annotations and relationships. Persisting it is
the caller's job; parsers never touch storage.
"""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from typing import Any, ClassVar, Optional

from doc_chipper.core.base_component import PipelineComponentBase
from doc_chipper.core.document import DocumentInput
from doc_chipper.core.exceptions import DocumentParsingError
from doc_chipper.core.file_types import FileTypeEnum
from doc_chipper.types.dicts import OpenContractDocExport
from doc_chipper.utils.logging import redact_sensitive_kwargs

logger = logging.getLogger(__name__)


class BaseParser(PipelineComponentBase, ABC):
    """Base class for all parsers."""

    supported_file_types: ClassVar[list[FileTypeEnum]] = []

    # Whether this parser splits paginated input into page-range chunks
    # (see BaseChunkedParser). Informational for callers sizing workloads.
    supports_chunking: ClassVar[bool] = False

    @abstractmethod
    def _parse_document_impl(
        self, document: DocumentInput, **all_kwargs: Any
    ) -> Optional[OpenContractDocExport]:
        """Parse ``document``; return None or raise DocumentParsingError on failure.

        Args:
            document: The document to parse.
            **all_kwargs: Resolved component settings merged with call-time
                keyword arguments.
        """

    def supports(self, document: DocumentInput) -> bool:
        """Whether this parser declares support for ``document``'s file type."""
        return document.file_type in self.supported_file_types

    def merge_kwargs(self, direct_kwargs: dict[str, Any]) -> dict[str, Any]:
        """Merge call-time kwargs over resolved component settings.

        Call-time kwargs are the most specific input and win on collisions,
        matching BaseEnricher and BaseFileConverter. Settings whose value is
        ``None`` or ``""`` (the "not set" placeholder, e.g. an unset SECRET)
        are dropped so they never reach the implementation as real values.

        OpenContracts let component settings win (its issue #2115: GUI-edited
        settings had to beat a legacy seed channel). Doc Chipper has no such
        channel, and with ambient env vars feeding settings, settings-win
        would let the environment silently override an explicit call.
        """
        component_settings = self.get_component_settings()
        return {
            **{k: v for k, v in component_settings.items() if v not in (None, "")},
            **direct_kwargs,
        }

    def parse_document(
        self, document: DocumentInput, **direct_kwargs: Any
    ) -> OpenContractDocExport:
        """Parse ``document`` into an export.

        Raises:
            DocumentParsingError: If parsing fails or the parser returns
                nothing. ``is_transient`` indicates whether a retry may help.
        """
        merged_kwargs = self.merge_kwargs(direct_kwargs)
        logger.info(
            "Parsing %s with %s (kwargs: %s)",
            document.label,
            self.__class__.__name__,
            redact_sensitive_kwargs(merged_kwargs),
        )
        result = self._parse_document_impl(document, **merged_kwargs)
        if result is None:
            raise DocumentParsingError(
                f"Parser {self.__class__.__name__} returned None for document {document.label}",
                is_transient=True,
            )
        return result
