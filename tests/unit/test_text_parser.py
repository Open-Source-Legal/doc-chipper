"""Tests for :class:`TxtParser` output (ported from OC's test_txt_ingestor_pipeline).

OpenContracts exercised TxtParser through the full Celery ``ingest_doc`` task
and asserted on the persisted database rows. Gremlins parsers return the
export instead of persisting it, so these tests assert on the export itself:
labels, span annotations, offsets and content.

Sentence chunking needs an installed spaCy English model. Tests that use it
are marked ``requires_spacy_model`` and skip when the model they need is not
installed.
"""

from __future__ import annotations

import pytest

from gremlins.constants import DEFAULT_SENTENCE_CHUNKER_MODEL, SPAN_LABEL
from gremlins.parsers.oc_text_parser import DEFAULT_CHUNKERS, TxtParser
from gremlins.parsers.text_chunkers import (
    PARAGRAPH_CHUNK_LABEL,
    SENTENCE_CHUNK_LABEL,
    SLIDING_WINDOW_CHUNK_LABEL,
    SentenceChunker,
)
from gremlins.types.enums import LabelType
from tests.helpers import SAMPLE_TXT_FILE_ONE_PATH, text_document

# Small English model used to exercise the sentence path when the (large)
# default model is not installed.
SMALL_SENTENCE_MODEL = "en_core_web_sm"

DOC_TITLE = "Test Doc"
DOC_DESCRIPTION = "Sample Text File"


def _spacy_model_installed(model: str) -> bool:
    """Whether ``model`` is an installed spaCy package (checked without loading it)."""
    try:
        import spacy.util
    except ImportError:
        return False
    return spacy.util.is_package(model)


def requires_spacy_model(model: str):
    """Mark a test as needing ``model`` and skip it when that model is absent."""

    def decorator(func):
        func = pytest.mark.requires_spacy_model(func)
        return pytest.mark.skipif(
            not _spacy_model_installed(model),
            reason=f"spaCy model '{model}' is not installed",
        )(func)

    return decorator


@pytest.fixture
def sample_document():
    return text_document(
        SAMPLE_TXT_FILE_ONE_PATH.read_text(encoding="utf-8"),
        title=DOC_TITLE,
        description=DOC_DESCRIPTION,
    )


def _assert_sentence_export(parsed, source: str) -> None:
    """Assertions from OC's ``test_ingest_txt``, applied to the export."""
    assert parsed["title"] == DOC_TITLE
    assert parsed["description"] == DOC_DESCRIPTION
    assert parsed["content"] == source
    assert parsed["pawls_file_content"] == []
    assert parsed["page_count"] == 1

    # The SENTENCE label is declared as a span label.
    sentence_label = parsed["text_labels"][SENTENCE_CHUNK_LABEL]
    assert sentence_label["text"] == SENTENCE_CHUNK_LABEL
    assert sentence_label["label_type"] == LabelType(SPAN_LABEL)

    annotations = parsed["labelled_text"]
    assert len(annotations) > 0, "Should produce structural annotations"

    first = annotations[0]
    assert first["annotationLabel"] == SENTENCE_CHUNK_LABEL
    assert first["annotation_type"] == SPAN_LABEL
    assert first["structural"] is True
    assert "start" in first["annotation_json"]
    assert "end" in first["annotation_json"]

    for annotation in annotations:
        assert annotation["rawText"].strip()
        span = annotation["annotation_json"]
        assert source[span["start"] : span["end"]] == annotation["rawText"]


@requires_spacy_model(DEFAULT_SENTENCE_CHUNKER_MODEL)
def test_parse_txt_default_sentence_chunker(sample_document):
    parsed = TxtParser().parse_document(sample_document)
    _assert_sentence_export(parsed, sample_document.text())


@requires_spacy_model(SMALL_SENTENCE_MODEL)
def test_parse_txt_sentence_chunker_small_model(sample_document):
    """Same assertions as the default-model test, runnable with the small model."""
    parsed = TxtParser().parse_document(
        sample_document,
        chunkers=[{"name": "sentence", "model": SMALL_SENTENCE_MODEL}],
    )
    _assert_sentence_export(parsed, sample_document.text())


def test_parser_supports_paragraph_chunker_via_kwargs(sample_document):
    """Benchmark-style override: swap sentence → paragraph chunking.

    Verifies that TxtParser accepts a ``chunkers=[...]`` kwarg which
    overrides the default sentence-level strategy for a single parse
    invocation, so benchmark runners can compare retrieval granularities
    without reconfiguring the component.
    """
    parsed = TxtParser().parse_document(sample_document, chunkers=[{"name": "paragraph"}])

    labelled = parsed["labelled_text"]
    assert len(labelled) > 0, "Paragraph chunker produced no chunks"
    assert all(ann["annotationLabel"] == PARAGRAPH_CHUNK_LABEL for ann in labelled), (
        "All override-produced annotations should carry the PARAGRAPH label"
    )


def test_parser_supports_stacked_chunkers(sample_document):
    """Stacking two chunkers produces annotations under both labels."""
    parsed = TxtParser().parse_document(
        sample_document,
        chunkers=[
            {"name": "paragraph"},
            {"name": "sliding_window", "window_size": 800, "overlap": 100},
        ],
    )

    labels = {ann["annotationLabel"] for ann in parsed["labelled_text"]}
    assert PARAGRAPH_CHUNK_LABEL in labels
    assert SLIDING_WINDOW_CHUNK_LABEL in labels
    assert set(parsed["text_labels"]) == labels


def test_chunkers_from_component_settings(sample_document):
    """``chunkers`` configured via component settings drive the parse."""
    parser = TxtParser(component_settings={"chunkers": [{"name": "paragraph"}]})
    parsed = parser.parse_document(sample_document)
    labels = {ann["annotationLabel"] for ann in parsed["labelled_text"]}
    assert labels == {PARAGRAPH_CHUNK_LABEL}


def test_non_list_chunkers_kwarg_raises(sample_document):
    with pytest.raises(TypeError):
        TxtParser().parse_document(sample_document, chunkers="paragraph")


def test_empty_document_parses_to_empty_export():
    """Empty input is a valid document with no annotations, not a failure."""
    parsed = TxtParser().parse_document(text_document(""), chunkers=[{"name": "paragraph"}])
    assert parsed["content"] == ""
    assert parsed["labelled_text"] == []
    assert parsed["description"] == ""


@requires_spacy_model(DEFAULT_SENTENCE_CHUNKER_MODEL)
def test_resolve_chunkers_falls_back_on_empty_override():
    """An empty ``chunkers=[]`` override must fall back to DEFAULT_CHUNKERS
    rather than silently producing a document with zero annotations."""
    resolved = TxtParser()._resolve_chunkers(override=[])

    assert len(resolved) == len(DEFAULT_CHUNKERS)
    assert isinstance(resolved[0], SentenceChunker)


@requires_spacy_model(SMALL_SENTENCE_MODEL)
def test_resolve_chunkers_falls_back_on_empty_override_small_model(monkeypatch):
    """Fallback logic, exercised with the default recipe pinned to the small model."""
    from gremlins.parsers import oc_text_parser

    small_default = [{"name": "sentence", "model": SMALL_SENTENCE_MODEL}]
    monkeypatch.setattr(oc_text_parser, "DEFAULT_CHUNKERS", small_default)
    resolved = TxtParser()._resolve_chunkers(override=[])

    assert len(resolved) == len(small_default)
    assert isinstance(resolved[0], SentenceChunker)
