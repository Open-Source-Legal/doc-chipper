"""Tests for the BaseEnricher abstract base class (settings injection)."""

from typing import ClassVar, cast

import pytest

from doc_chipper.core.enricher import BaseEnricher
from doc_chipper.core.file_types import FileTypeEnum
from doc_chipper.types.dicts import OpenContractDocExport
from tests.helpers import pdf_document, text_document


class _RecordingEnricher(BaseEnricher):
    """Test enricher that records what ``enrich_document`` forwards."""

    title = "Recording Enricher"
    supported_file_types: ClassVar[list[FileTypeEnum]] = [FileTypeEnum.PDF]

    def _enrich_document_impl(self, document, export_data, **all_kwargs):
        self.received_kwargs = dict(all_kwargs)
        self.received_document = document
        return export_data


def _export() -> OpenContractDocExport:
    return cast(OpenContractDocExport, {"labelled_text": []})


def test_direct_kwargs_forwarded():
    """enrich_document forwards the document and direct kwargs to the impl."""
    enricher = _RecordingEnricher()
    document = pdf_document(b"%PDF-1.4", document_id="11")
    export = _export()

    result = enricher.enrich_document(document, export, foo="bar")

    assert result is export
    assert enricher.received_document is document
    assert enricher.received_kwargs == {"foo": "bar"}


def test_component_settings_merged_and_overridden():
    """Direct kwargs override component settings; settings-only keys still arrive."""
    enricher = _RecordingEnricher(
        component_settings={"foo": "from_settings", "baz": "settings_only"}
    )
    enricher.enrich_document(pdf_document(b"%PDF-1.4"), _export(), foo="direct")

    assert enricher.received_kwargs == {"foo": "direct", "baz": "settings_only"}


def test_supports_matches_file_type():
    enricher = _RecordingEnricher()
    assert enricher.supports(pdf_document(b"%PDF-1.4"))
    assert not enricher.supports(text_document("plain text"))


def test_base_enricher_is_abstract():
    """BaseEnricher cannot be instantiated directly."""
    with pytest.raises(TypeError):
        BaseEnricher()  # type: ignore[abstract]
