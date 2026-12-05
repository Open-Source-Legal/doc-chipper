"""Tests for BaseParser.

Ported from OpenContracts' ``test_base_pipeline_parser.py``. OC exercised the
parser through the Celery ``ingest_doc`` task and persisted the export with
``save_parsed_data``; Doc Chipper parsers are storage-free, so these tests call
``parse_document`` directly with a :class:`DocumentInput` and assert on the
kwargs the implementation receives and the export it returns.
"""

from dataclasses import dataclass, field
from typing import Any, Optional, cast
from unittest.mock import patch

import pytest

from doc_chipper.core.document import DocumentInput
from doc_chipper.core.exceptions import DocumentParsingError
from doc_chipper.core.file_types import FileTypeEnum
from doc_chipper.core.parser import BaseParser
from doc_chipper.core.settings_schema import PipelineSetting, SettingType
from doc_chipper.types.dicts import (
    OpenContractDocExport,
    OpenContractsAnnotationPythonType,
    OpenContractsRelationshipPythonType,
)


def _minimal_export() -> OpenContractDocExport:
    return {
        "title": "Test",
        "content": "Test content",
        "description": "",
        "pawls_file_content": [],
        "page_count": 1,
        "doc_labels": [],
        "labelled_text": [],
    }


def _doc() -> DocumentInput:
    return DocumentInput(data=b"%PDF-1.7\n%%EOF\n", filename="test.pdf", document_id="42")


class MockParser(BaseParser):
    title = "MockParser"
    description = "A parser for testing kwargs passing."
    author = "Tests"
    supported_file_types = [FileTypeEnum.PDF]

    def _parse_document_impl(self, document, **all_kwargs) -> Optional[OpenContractDocExport]:
        return None


class MergePrecedenceParser(BaseParser):
    title = "MergePrecedenceParser"

    @dataclass
    class Settings:
        foo: str = field(
            default="settings_default",
            metadata={
                "pipeline_setting": PipelineSetting(
                    setting_type=SettingType.OPTIONAL,
                    description="Test field for merge-precedence coverage.",
                    env_var="MERGE_PRECEDENCE_FOO",
                )
            },
        )

    def _parse_document_impl(self, document, **all_kwargs):
        return None


class EmptyPlaceholderParser(BaseParser):
    title = "EmptyPlaceholderParser"

    @dataclass
    class Settings:
        api_key: str = field(
            default="",
            metadata={
                "pipeline_setting": PipelineSetting(
                    setting_type=SettingType.SECRET,
                    description="Test secret field for empty-placeholder coverage.",
                )
            },
        )

    def _parse_document_impl(self, document, **all_kwargs):
        return None


# ---------------------------------------------------------------------------
# Ported
# ---------------------------------------------------------------------------


def test_parser_kwargs_passing():
    """Component settings reach ``_parse_document_impl`` as kwargs.

    OC: ingest_doc looked up an ephemeral parser and forwarded its
    PipelineSettings parser_kwargs.
    """
    parser = MockParser(component_settings={"test_key": "test_value"}, environ={})
    doc = _doc()
    with patch.object(
        MockParser, "_parse_document_impl", return_value=_minimal_export()
    ) as mock_parse:
        result = parser.parse_document(doc)

    assert mock_parse.called
    args, call_kwargs = mock_parse.call_args
    assert args == (doc,)
    assert call_kwargs["test_key"] == "test_value"
    assert result == _minimal_export()


def test_direct_kwargs_win_over_component_settings():
    """Call-time kwargs win on key collision (OpenContracts' issue #2115
    settings-win rule is deliberately not carried over); keys unique to either
    side pass through unchanged."""
    parser = MergePrecedenceParser(
        component_settings={"foo": "from_component_settings"}, environ={}
    )
    with patch.object(
        MergePrecedenceParser, "_parse_document_impl", return_value=_minimal_export()
    ) as mock_impl:
        parser.parse_document(
            _doc(), foo="from_direct_kwargs", only_in_direct_kwargs="kw_only_value"
        )

    _, call_kwargs = mock_impl.call_args
    assert call_kwargs["foo"] == "from_direct_kwargs"
    assert call_kwargs["only_in_direct_kwargs"] == "kw_only_value"


def test_empty_component_settings_value_does_not_clobber_direct_kwargs():
    """An empty-string placeholder in component settings must not override a
    real value supplied at call time (e.g. an unset SECRET api_key)."""
    parser = EmptyPlaceholderParser(component_settings={"api_key": ""}, environ={})
    with patch.object(
        EmptyPlaceholderParser, "_parse_document_impl", return_value=_minimal_export()
    ) as mock_impl:
        parser.parse_document(_doc(), api_key="real-secret-value")

    _, call_kwargs = mock_impl.call_args
    assert call_kwargs["api_key"] == "real-secret-value"


def test_mock_parser_relationship_export_returned_unchanged():
    """A parser returning annotations + relationships hands them back as-is.

    OC additionally persisted them via save_parsed_data (dropped: storage is
    the caller's job in Doc Chipper).
    """
    annotation_data = [
        {
            "id": "a1",
            "annotationLabel": "MockLabelA",
            "rawText": "Hello World",
            "page": 1,
            "annotation_json": {"bounds": [0, 0, 10, 10]},
            "parent_id": None,
            "annotation_type": None,
            "structural": False,
        },
        {
            "id": "a2",
            "annotationLabel": "MockLabelB",
            "rawText": "Foo Bar",
            "page": 1,
            "annotation_json": {"bounds": [10, 10, 20, 20]},
            "parent_id": "a1",
            "annotation_type": None,
            "structural": True,
        },
    ]
    relationship_data = [
        {
            "id": "r1",
            "relationshipLabel": "MockRelLabelA",
            "source_annotation_ids": ["a1"],
            "target_annotation_ids": ["a2"],
        }
    ]

    class LocalMockParser(BaseParser):
        def _parse_document_impl(self, document, **kwargs) -> Optional[OpenContractDocExport]:
            return {
                "title": "Mock Document Title",
                "content": "Some sample content for this mock doc.",
                "description": None,
                "pawls_file_content": [],
                "page_count": 1,
                "doc_labels": [],
                "labelled_text": cast(list[OpenContractsAnnotationPythonType], annotation_data),
                "relationships": cast(list[OpenContractsRelationshipPythonType], relationship_data),
            }

    parsed = LocalMockParser(environ={}).parse_document(_doc())
    assert parsed["title"] == "Mock Document Title"
    assert parsed["labelled_text"] == annotation_data
    assert parsed["relationships"] == relationship_data
    by_id = {a["id"]: a for a in parsed["labelled_text"]}
    assert by_id["a1"]["parent_id"] is None
    assert by_id["a2"]["parent_id"] == "a1"
    assert by_id["a2"]["structural"] is True


def test_parse_document_raises_on_none_return():
    """A None return becomes a transient DocumentParsingError (OC: process_document)."""
    parser = MockParser(environ={})
    with pytest.raises(DocumentParsingError) as exc_info:
        parser.parse_document(_doc())
    assert exc_info.value.is_transient is True
    assert "returned None" in str(exc_info.value)
    assert "MockParser" in str(exc_info.value)
    assert "42" in str(exc_info.value)  # document label (document_id)


# ---------------------------------------------------------------------------
# New: merge_kwargs rules
# ---------------------------------------------------------------------------


class TestMergeKwargs:
    def test_direct_kwargs_win(self):
        parser = MockParser(component_settings={"a": 1, "c": 4}, environ={})
        assert parser.merge_kwargs({"a": 2, "b": 3}) == {"a": 2, "b": 3, "c": 4}

    @pytest.mark.parametrize("falsy", [None, ""])
    def test_none_and_empty_string_never_override_caller(self, falsy):
        parser = MockParser(component_settings={"a": falsy}, environ={})
        assert parser.merge_kwargs({"a": "caller"}) == {"a": "caller"}

    @pytest.mark.parametrize("falsy", [None, ""])
    def test_none_and_empty_string_dropped_when_caller_silent(self, falsy):
        parser = MockParser(component_settings={"a": falsy}, environ={})
        assert parser.merge_kwargs({}) == {}

    @pytest.mark.parametrize("value", [0, False, [], {}])
    def test_other_falsy_values_are_kept(self, value):
        """Only None and "" are "not set"; 0/False/empty containers are real values."""
        parser = MockParser(component_settings={"a": value}, environ={})
        assert parser.merge_kwargs({}) == {"a": value}

    def test_caller_beats_env_sourced_value(self):
        parser = MergePrecedenceParser(environ={"MERGE_PRECEDENCE_FOO": "from-env"})
        assert parser.merge_kwargs({"foo": "caller"}) == {"foo": "caller"}
        assert parser.merge_kwargs({}) == {"foo": "from-env"}

    def test_direct_kwargs_not_mutated(self):
        parser = MockParser(component_settings={"a": 1}, environ={})
        direct: dict[str, Any] = {"a": 2}
        parser.merge_kwargs(direct)
        assert direct == {"a": 2}


# ---------------------------------------------------------------------------
# New: supports()
# ---------------------------------------------------------------------------


class TestSupports:
    def test_supported_type(self):
        assert MockParser(environ={}).supports(_doc())

    def test_unsupported_type(self):
        doc = DocumentInput(data=b"hi", filename="a.txt")
        assert not MockParser(environ={}).supports(doc)

    def test_unknown_mime_type(self):
        doc = DocumentInput(data=b"hi", filename="a.bin")
        assert doc.file_type is None
        assert not MockParser(environ={}).supports(doc)

    def test_default_supports_nothing(self):
        assert not MergePrecedenceParser(environ={}).supports(_doc())
        assert MergePrecedenceParser.supports_chunking is False

    def test_abstract_impl_required(self):
        with pytest.raises(TypeError):
            BaseParser()  # type: ignore[abstract]


def test_parse_document_logs_redacted_kwargs(caplog):
    parser = MockParser(component_settings={"api_key": "super-secret"}, environ={})
    with patch.object(MockParser, "_parse_document_impl", return_value=_minimal_export()):
        with caplog.at_level("INFO", logger="doc_chipper.core.parser"):
            parser.parse_document(_doc())
    assert "super-secret" not in caplog.text
    assert "MockParser" in caplog.text
