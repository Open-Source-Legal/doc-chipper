import logging
from typing import Optional

from doc_chipper.core.document import DocumentInput
from doc_chipper.core.file_types import FileTypeEnum
from doc_chipper.core.parser import BaseParser
from doc_chipper.types.dicts import OpenContractDocExport

logger = logging.getLogger(__name__)


class MarkdownParser(BaseParser):
    """
    No-op parser for Markdown and CAML files.

    Stores the raw text content without creating structural annotations.
    Used for corpus article files (Readme.CAML) and other markdown documents
    that should be rendered by the frontend, not processed by the NLP pipeline.
    """

    title = "Markdown Parser"
    description = "Stores markdown/CAML files without NLP processing."
    author = "OpenContracts"
    dependencies = []
    supported_file_types = [FileTypeEnum.MD]

    def _parse_document_impl(
        self, document: DocumentInput, **all_kwargs
    ) -> Optional[OpenContractDocExport]:
        """Return the document's decoded text with no annotations.

        The bytes are decoded as UTF-8 (undecodable bytes are replaced). The
        export ``description`` is taken from ``document.description``
        when present.
        """
        logger.info(f"MarkdownParser - Storing doc {document.label} (no-op parse)")

        result: OpenContractDocExport = {
            "title": document.title or "",
            "content": document.text(),
            "description": document.description,
            "pawls_file_content": [],
            "page_count": 1,
            "doc_labels": [],
            "labelled_text": [],
        }
        return result
