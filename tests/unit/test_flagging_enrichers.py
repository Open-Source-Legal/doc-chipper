"""G7 flag-not-rewrite enrichers: repeated headers/footers, hyphenation, language.

Every test also checks the invariant these enrichers exist for: ``content``
and the PAWLs tokens come back byte-identical.
"""

import io
import json
from copy import deepcopy

import pytest
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from doc_chipper.constants import SPAN_LABEL, TOKEN_LABEL
from doc_chipper.core.parser import BaseParser
from doc_chipper.enrichers.hyphenation_enricher import HyphenationEnricher
from doc_chipper.enrichers.language_enricher import LanguageEnricher, detect_language
from doc_chipper.enrichers.repeated_header_footer_enricher import (
    RepeatedHeaderFooterEnricher,
    group_lines,
)
from doc_chipper.pipeline import PipelineOptions, run_pipeline
from doc_chipper.registry import ComponentKind, list_components
from doc_chipper.utils.pdf_token_extraction import extract_pawls_tokens_from_pdf
from tests.helpers import pdf_document, text_document

ENGLISH = (
    "The Supplier shall deliver the goods to the Buyer and the Buyer shall pay for "
    "them in accordance with the terms of this agreement, which are binding."
)
FRENCH = (
    "Le fournisseur doit livrer les marchandises dans les délais prévus et le "
    "prix est payable par virement sur le compte du vendeur pour la commande."
)


def _tok(x, y, text, w=None, h=10):
    return {"x": x, "y": y, "width": w or 6 * len(text), "height": h, "text": text}


def _line(y, text, x=72):
    tokens, cursor = [], x
    for word in text.split():
        tokens.append(_tok(cursor, y, word))
        cursor += 6 * len(word) + 4
    return tokens


def _page(index, *lines):
    return {
        "page": {"width": 612, "height": 792, "index": index},
        "tokens": [t for line in lines for t in line],
    }


def _pdf_export(pages):
    content = "\n".join(" ".join(t["text"] for t in p["tokens"]) for p in pages)
    return {
        "title": "",
        "content": content,
        "page_count": len(pages),
        "pawls_file_content": pages,
        "labelled_text": [{"id": "enr_hf_0", "annotationLabel": "EXISTING"}],
        "doc_labels": [],
    }


def _enrich(enricher, document, export):
    before = deepcopy(export)
    result = enricher.enrich_document(document, export)
    # G7: nothing is rewritten.
    assert result["content"] == before["content"]
    assert json.dumps(result.get("pawls_file_content")) == json.dumps(
        before.get("pawls_file_content")
    )
    assert result["labelled_text"][: len(before["labelled_text"])] == before["labelled_text"]
    return result, result["labelled_text"][len(before["labelled_text"]) :]


def _five_page_export():
    return _pdf_export(
        [
            _page(
                i,
                _line(20, "ACME CORP CONFIDENTIAL"),
                _line(100, f"Body text unique to page {i} number {i * 7}"),
                _line(400, f"Section {i} discusses item {i}", x=300),
                _line(770, f"Page {i + 1} of 5"),
            )
            for i in range(5)
        ]
    )


# --------------------------------------------------------------------------- #
# repeated_header_footer
# --------------------------------------------------------------------------- #
def test_headers_and_footers_are_flagged_on_every_page():
    export = _five_page_export()
    _, added = _enrich(RepeatedHeaderFooterEnricher(environ={}), pdf_document(b"%PDF"), export)
    headers = [a for a in added if a["annotationLabel"] == "REPEATED_HEADER"]
    footers = [a for a in added if a["annotationLabel"] == "REPEATED_FOOTER"]
    assert [a["page"] for a in headers] == [0, 1, 2, 3, 4]
    assert [a["rawText"] for a in footers] == [f"Page {i} of 5" for i in range(1, 6)]
    assert headers[0]["rawText"] == "ACME CORP CONFIDENTIAL"
    for annotation in added:
        assert annotation["annotation_type"] == TOKEN_LABEL
        assert annotation["structural"] is True
        page_json = annotation["annotation_json"][str(annotation["page"])]
        assert page_json["tokensJsons"][0]["pageIndex"] == annotation["page"]
    # Ids never collide with existing annotations.
    assert "enr_hf_0" not in {a["id"] for a in added}
    assert len({a["id"] for a in added}) == len(added)


def test_body_text_and_rare_margin_lines_are_not_flagged():
    export = _five_page_export()
    export["pawls_file_content"][0]["tokens"] += _line(40, "Draft only on the first page")
    _, added = _enrich(RepeatedHeaderFooterEnricher(environ={}), pdf_document(b"%PDF"), export)
    texts = {a["rawText"] for a in added}
    assert "Draft only on the first page" not in texts
    assert not any("Body" in t or "Section" in t for t in texts)


def test_short_documents_are_left_alone():
    export = _pdf_export(_five_page_export()["pawls_file_content"][:2])
    result = RepeatedHeaderFooterEnricher(environ={}).enrich_document(pdf_document(b"%PDF"), export)
    assert result is export


def test_group_lines_orders_rows_then_columns():
    tokens = [_tok(200, 100, "b"), _tok(72, 101, "a"), _tok(72, 130, "c")]
    assert group_lines(tokens, [0, 1, 2]) == [[1, 0], [2]]


# --------------------------------------------------------------------------- #
# hyphen_join
# --------------------------------------------------------------------------- #
def test_pdf_line_break_hyphenation_is_flagged_with_the_joined_word():
    page = _page(
        0,
        [_tok(72, 100, "The"), _tok(110, 100, "agree-")],
        [_tok(72, 114, "ment"), _tok(110, 114, "binds"), _tok(150, 114, "Smith-")],
        [_tok(72, 128, "Jones"), _tok(110, 128, "and"), _tok(150, 128, "well-known")],
    )
    export = _pdf_export([page])
    _, added = _enrich(HyphenationEnricher(environ={}), pdf_document(b"%PDF"), export)
    assert len(added) == 1
    annotation = added[0]
    assert annotation["annotationLabel"] == "HYPHENATED_WORD"
    assert annotation["long_description"] == "agreement"
    assert annotation["rawText"] == "agree- ment"
    assert [t["tokenIndex"] for t in annotation["annotation_json"]["0"]["tokensJsons"]] == [1, 2]


def test_text_hyphenation_is_a_span():
    content = "The agree-\nment is binding.\nSmith-\nJones signed. A pre-\n2020 deal."
    export = {"content": content, "labelled_text": [], "pawls_file_content": []}
    _, added = _enrich(HyphenationEnricher(environ={}), text_document(content), export)
    assert len(added) == 1
    span = added[0]["annotation_json"]
    assert added[0]["annotation_type"] == SPAN_LABEL
    assert content[span["start"] : span["end"]] == "agree-\nment"
    assert added[0]["long_description"] == "agreement"


# --------------------------------------------------------------------------- #
# language
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("text, expected", [(ENGLISH, "en"), (FRENCH, "fr"), ("Too short.", None)])
def test_detect_language(text, expected):
    assert detect_language(text) == expected


def test_text_document_language_and_foreign_paragraph():
    content = f"{ENGLISH}\n\n{ENGLISH}\n\n{FRENCH}\n\nSigned."
    export = {"content": content, "labelled_text": [], "doc_labels": [], "pawls_file_content": []}
    result, added = _enrich(LanguageEnricher(environ={}), text_document(content), export)
    assert result["doc_labels"] == ["LANGUAGE_EN"]
    assert [a["annotationLabel"] for a in added] == ["LANGUAGE_FR"]
    span = added[0]["annotation_json"]
    assert content[span["start"] : span["end"]] == FRENCH


def test_pdf_pages_are_classified():
    pages = [
        _page(0, _line(100, ENGLISH)),
        _page(1, _line(100, ENGLISH)),
        _page(2, _line(100, FRENCH)),
    ]
    export = _pdf_export(pages)
    result, added = _enrich(LanguageEnricher(environ={}), pdf_document(b"%PDF"), export)
    assert result["doc_labels"] == ["LANGUAGE_EN"]
    assert [(a["annotationLabel"], a["page"]) for a in added] == [("LANGUAGE_FR", 2)]


def test_undetermined_documents_are_unchanged():
    export = {
        "content": "12 34 56",
        "labelled_text": [],
        "doc_labels": [],
        "pawls_file_content": [],
    }
    result = LanguageEnricher(environ={}).enrich_document(text_document("12 34 56"), export)
    assert result is export


# --------------------------------------------------------------------------- #
# Registration and a real PDF through the pipeline
# --------------------------------------------------------------------------- #
def test_enrichers_are_registered():
    assert {"repeated_header_footer", "hyphen_join", "language"} <= set(
        list_components(ComponentKind.ENRICHER)
    )


def _real_pdf() -> bytes:
    buf = io.BytesIO()
    pdf = canvas.Canvas(buf, pagesize=letter)
    for page in range(4):
        pdf.setFont("Helvetica", 10)
        pdf.drawString(72, 760, "ACME CORP CONFIDENTIAL")
        pdf.drawString(72, 300, f"Clause {page + 1}. The parties to this agree-")
        pdf.drawString(72, 286, "ment shall act in good faith and with care.")
        pdf.drawString(290, 30, f"Page {page + 1}")
        pdf.showPage()
    pdf.save()
    return buf.getvalue()


class PlumberParser(BaseParser):
    """Build an export with the in-process pdfplumber token extraction."""

    def _parse_document_impl(self, document, **kwargs):
        pages, *_, content = extract_pawls_tokens_from_pdf(document.data)
        return {
            "title": "",
            "content": content,
            "page_count": len(pages),
            "pawls_file_content": pages,
            "labelled_text": [],
            "doc_labels": [],
        }


def test_real_pdf_through_the_pipeline():
    result = run_pipeline(
        pdf_document(_real_pdf()),
        PipelineOptions(
            parser=f"{__name__}.PlumberParser",
            enrichers=["repeated_header_footer", "hyphen_join", "language"],
            token_offsets=True,
        ),
    )
    assert result.enrichers_applied == ["repeated_header_footer", "hyphen_join", "language"]
    labels = [a["annotationLabel"] for a in result.export["labelled_text"]]
    assert labels.count("REPEATED_HEADER") == 4
    assert labels.count("REPEATED_FOOTER") == 4
    hyphenated = [
        a for a in result.export["labelled_text"] if a["annotationLabel"] == "HYPHENATED_WORD"
    ]
    assert len(hyphenated) == 4
    assert {a["long_description"] for a in hyphenated} == {"agreement"}
    assert result.export["doc_labels"] == ["LANGUAGE_EN"]
    assert "agree-" in result.export["content"]  # untouched


def test_numbered_headings_on_successive_pages_are_not_running_headers():
    pages = [
        _page(i, _line(20, f"ARTICLE {i + 1}"), _line(300, f"Terms of article {i + 1}"))
        for i in range(4)
    ]
    export = _pdf_export(pages)
    _, added = _enrich(RepeatedHeaderFooterEnricher(environ={}), pdf_document(b"%PDF"), export)
    assert added == []
