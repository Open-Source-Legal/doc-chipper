"""Abstract thumbnail generator: document bytes in, image bytes out."""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from typing import Any, ClassVar, Optional

from gremlins.core.base_component import PipelineComponentBase
from gremlins.core.document import DocumentInput
from gremlins.core.file_types import FileTypeEnum

logger = logging.getLogger(__name__)

DEFAULT_THUMBNAIL_DIMENSIONS = {"height": 300, "width": 300}
_TEXT_FILE_TYPES = frozenset({FileTypeEnum.TXT, FileTypeEnum.MD})


class BaseThumbnailGenerator(PipelineComponentBase, ABC):
    """Base class for thumbnail generators."""

    supported_file_types: ClassVar[list[FileTypeEnum]] = []

    @abstractmethod
    def _generate_thumbnail_impl(
        self, txt_content: Optional[str], pdf_bytes: Optional[bytes], **all_kwargs: Any
    ) -> Optional[tuple[bytes, str]]:
        """Render a thumbnail.

        Args:
            txt_content: Decoded text for text-like documents, else None.
            pdf_bytes: The document's raw bytes (PDF, DOCX, ...), named for
                parity with OpenContracts where the binary lived in
                ``Document.pdf_file`` whatever its format.
            **all_kwargs: Resolved settings plus call-time kwargs (``height``,
                ``width``, ...).

        Returns:
            ``(image_bytes, extension)`` or None if nothing could be rendered.
        """

    def supports(self, document: DocumentInput) -> bool:
        return document.file_type in self.supported_file_types

    def generate_thumbnail(
        self, document: DocumentInput, **kwargs: Any
    ) -> Optional[tuple[bytes, str]]:
        """Generate a thumbnail for ``document``.

        Merge order: default dimensions, then component settings, then
        call-time kwargs.
        """
        txt_content = (
            document.text() if document.file_type in _TEXT_FILE_TYPES else None
        )
        merged_kwargs = {
            **DEFAULT_THUMBNAIL_DIMENSIONS,
            **self.get_component_settings(),
            **kwargs,
        }
        logger.info(
            "Generating thumbnail for %s with %s",
            document.label,
            self.__class__.__name__,
        )
        return self._generate_thumbnail_impl(
            txt_content, bytes(document.data), **merged_kwargs
        )
