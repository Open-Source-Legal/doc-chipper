"""Abstract parser: document bytes in, ``OpenContractDocExport`` out.

The export format is byte-for-byte the one OpenContracts imports
(``gremlins.types.dicts.OpenContractDocExport``): extracted text, PAWLs
page/token layers, structural annotations and relationships. Persisting it is
the caller's job; parsers never touch storage.
"""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from typing import Any, ClassVar, Optional

from gremlins.core.base_component import PipelineComponentBase
from gremlins.core.document import DocumentInput
from gremlins.core.exceptions import DocumentParsingError
from gremlins.core.file_types import FileTypeEnum
from gremlins.types.dicts import OpenContractDocExport
from gremlins.utils.logging import redact_sensitive_kwargs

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
        """Merge resolved component settings over call-time kwargs.

        Component settings win on key collisions, EXCEPT that a falsy value
        (``None`` or ``""``) never overrides a value supplied at call time.
        Empty string is the "not set" placeholder convention — an unset SECRET
        field must not clobber a key the caller passed explicitly.
        """
        component_settings = self.get_component_settings()
        return {
            **direct_kwargs,
            **{k: v for k, v in component_settings.items() if v not in (None, "")},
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
                f"Parser {self.__class__.__name__} returned None for "
                f"document {document.label}",
                is_transient=True,
            )
        return result
