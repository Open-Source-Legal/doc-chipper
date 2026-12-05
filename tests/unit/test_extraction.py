"""The shared result contract: ``Extraction``, ``Diagnostic`` and ``classify_error``."""

import pytest

import doc_chipper
from doc_chipper.core.exceptions import (
    ComponentNotFoundError,
    DocumentParsingError,
    FileConversionError,
)
from doc_chipper.extraction import (
    DIAGNOSTIC_CODES,
    Diagnostic,
    Extraction,
    PipelineResult,
    classify_error,
)
from doc_chipper.options import PipelineOptions
from tests.helpers import text_document


def test_pipeline_result_is_an_alias():
    assert PipelineResult is Extraction
    from doc_chipper import pipeline

    assert pipeline.PipelineResult is Extraction


@pytest.mark.parametrize(
    "exc, expected",
    [
        (DocumentParsingError("x", is_transient=True), (True, None)),
        (DocumentParsingError("x", is_transient=False, code="encrypted"), (False, "encrypted")),
        (FileConversionError("x"), (True, None)),
        (ComponentNotFoundError("nope"), (False, None)),
        (ValueError("bad"), (False, None)),
        (TypeError("bad"), (False, None)),
        (ConnectionError("blip"), (True, None)),
        (RuntimeError("?"), (True, None)),
    ],
)
def test_classify_error(exc, expected):
    assert classify_error(exc) == expected


def test_doc_chipper_error_defaults_keep_old_signature():
    err = DocumentParsingError("x", False)
    assert err.is_transient is False and err.code is None and err.diagnostics == []


def test_diagnostic_round_trip():
    diagnostic = Diagnostic("partial", "skipped", page=2, component="pdf_outline")
    assert Diagnostic.from_dict(diagnostic.to_dict()) == diagnostic
    assert "encrypted" in DIAGNOSTIC_CODES


def test_top_level_extract_runs_the_pipeline():
    result = doc_chipper.extract(
        text_document("One.\n\nTwo."),
        PipelineOptions(settings={"text": {"chunkers": [{"name": "paragraph"}]}}),
    )
    assert isinstance(result, Extraction)
    assert result.parser == "text"
    assert result.export["content"] == "One.\n\nTwo."
    assert result.converted_pdf is None
