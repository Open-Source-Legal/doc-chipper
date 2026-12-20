"""The export types come from ``contract-data-model``, and the pipeline writes them.

``doc_chipper.types`` re-exports that package, which OpenContracts, Tabula
Razer and PlasmaPDF share. The pipeline tests check real output against the
JSON Schema the package ships, so a parser cannot drift from the shared shape.
"""

import json
from unittest.mock import patch

import contract_data_model
import pytest
from contract_data_model.schema import exported_types
from contract_data_model.validation import violations
from typing_extensions import is_typeddict

from doc_chipper.core.document import DocumentInput
from doc_chipper.options import PipelineOptions
from doc_chipper.pipeline import run_pipeline
from doc_chipper.types import dicts, enums
from doc_chipper.utils.compact_pawls import expand_pawls_pages
from tests.helpers import make_test_pdf, pdf_document, text_document
from tests.unit.test_warp_ingest_parser import MockResponse, _sample_response

AGREEMENT = (
    "Mutual Non-Disclosure Agreement\n\n"
    "This Agreement is entered into by Alder Robotics, Inc. and Birchfield Labs LLC.\n\n"
    "1. Term\n\nThis Agreement remains in effect for two (2) years."
)
PARAGRAPHS = {"text": {"chunkers": [{"name": "paragraph"}]}}


def _as_json(export):
    return json.loads(json.dumps(export))


def test_dicts_reexports_every_shared_type_as_the_same_object():
    shared = {name: tp for name, tp in exported_types().items() if is_typeddict(tp)}

    assert set(dicts.__all__) == set(shared)
    for name, tp in shared.items():
        assert getattr(dicts, name) is tp, name


def test_the_wire_enums_are_the_shared_enums():
    assert enums.LabelType is contract_data_model.LabelType
    assert enums.ContentModality is contract_data_model.ContentModality


def test_text_pipeline_output_is_a_document_export():
    result = run_pipeline(text_document(AGREEMENT), PipelineOptions(settings=PARAGRAPHS))

    export = _as_json(result.export)
    assert len(export["labelled_text"]) == 4
    assert violations(export, "OpenContractDocExport") == []


def test_markdown_pipeline_output_is_a_document_export():
    document = DocumentInput(data=b"# Title\n\nBody.\n", filename="a.md", mime_type="text/markdown")

    export = _as_json(run_pipeline(document).export)

    assert export["content"].startswith("# Title")
    assert violations(export, "OpenContractDocExport") == []


@pytest.mark.parametrize("token_offsets", [False, True])
def test_pdf_pipeline_output_is_a_document_export(token_offsets):
    """Token annotations over a PAWLS layer, with and without character offsets."""
    options = PipelineOptions(parser="warp_ingest", token_offsets=token_offsets)
    with patch(
        "doc_chipper.parsers.warp_ingest_parser.requests.post",
        return_value=MockResponse(200, _sample_response()),
    ):
        result = run_pipeline(pdf_document(make_test_pdf(1)), options)

    export = _as_json(result.export)
    token = export["pawls_file_content"][0]["tokens"][0]
    assert ("char_start" in token) is token_offsets
    assert "tokensJsons" in export["labelled_text"][0]["annotation_json"]["0"]
    assert violations(export, "OpenContractDocExport") == []


@pytest.mark.parametrize("token_offsets", [False, True])
def test_compact_pipeline_round_trip(token_offsets):
    response = _sample_response()
    tokens = response["result"]["pawls_file_content"][0]["tokens"]
    image = {**tokens[0], "text": "", "is_image": True, "image_path": "figure.png", "format": "png"}
    tokens.extend([image, {**tokens[0], "text": "document"}])
    options = PipelineOptions(parser="warp_ingest", compact_pawls=True, token_offsets=token_offsets)
    with patch(
        "doc_chipper.parsers.warp_ingest_parser.requests.post",
        return_value=MockResponse(200, response),
    ):
        export = _as_json(run_pipeline(pdf_document(make_test_pdf(1)), options).export)

    layer = export["pawls_file_content"]
    assert violations(layer, "CompactPawlsType") == []
    page = layer["p"][0]
    assert page["t"][1][5] == {"p": "figure.png", "f": "png"}
    if token_offsets:
        assert page["o"] == [0, None, 7]
    else:
        assert "o" not in page

    expanded = expand_pawls_pages(layer)
    assert expanded[0]["tokens"][1] == image
    last = expanded[0]["tokens"][2]
    if token_offsets:
        assert export["content"][last["char_start"] : last["char_end"]] == "document"
    else:
        assert "char_start" not in last
    assert violations({**export, "pawls_file_content": expanded}, "OpenContractDocExport") == []


def test_compact_pipeline_retains_expanded_pages_over_the_limit():
    with (
        patch("doc_chipper.utils.compact_pawls.MAX_TOKENS_PER_PAGE", 0),
        patch(
            "doc_chipper.parsers.warp_ingest_parser.requests.post",
            return_value=MockResponse(200, _sample_response()),
        ),
    ):
        result = run_pipeline(
            pdf_document(make_test_pdf(1)),
            PipelineOptions(parser="warp_ingest", compact_pawls=True),
        )
    export = _as_json(result.export)
    assert export["pawls_file_content"][0]["tokens"][0]["text"] == "Sample"
    assert violations(export, "OpenContractDocExport") == []
