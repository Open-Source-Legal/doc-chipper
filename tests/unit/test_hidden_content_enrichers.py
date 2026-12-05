"""G4 detectors: leaky PDF redactions and hidden DOCX content (golden fixtures)."""

import io
import zipfile

import pytest
from pypdf import PdfReader, PdfWriter
from pypdf.generic import ArrayObject, DictionaryObject, FloatObject, NameObject
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from doc_chipper.core.document import DocumentInput
from doc_chipper.core.exceptions import DocumentEnrichmentError
from doc_chipper.core.parser import BaseParser
from doc_chipper.enrichers.docx_hidden_content_enricher import DocxHiddenContentEnricher, scan_docx
from doc_chipper.enrichers.pdf_redaction_enricher import PdfRedactionEnricher, _is_dark
from doc_chipper.options import PipelineOptions
from doc_chipper.pipeline import run_pipeline
from doc_chipper.utils.pdf_token_extraction import extract_pawls_tokens_from_pdf
from tests.helpers import pdf_document

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


# --------------------------------------------------------------------------- #
# PDF redaction
# --------------------------------------------------------------------------- #
def _pdf(draw) -> bytes:
    buf = io.BytesIO()
    pdf = canvas.Canvas(buf, pagesize=letter)
    pdf.setFont("Helvetica", 12)
    pdf.drawString(72, 700, "Visible preamble text.")
    draw(pdf)
    pdf.showPage()
    pdf.save()
    return buf.getvalue()


def _leaky(pdf):
    pdf.drawString(72, 650, "SECRET ACCOUNT 12345")
    pdf.setFillColorRGB(0, 0, 0)
    pdf.rect(68, 645, 180, 18, fill=1, stroke=0)


def _properly_redacted(pdf):
    # Text removed; box with a white label on top.
    pdf.setFillColorRGB(0, 0, 0)
    pdf.rect(68, 645, 180, 18, fill=1, stroke=0)
    pdf.setFillColorRGB(1, 1, 1)
    pdf.drawString(72, 650, "REDACTED")


def _with_redact_annotation(data: bytes) -> bytes:
    writer = PdfWriter(clone_from=PdfReader(io.BytesIO(data)))
    annotation = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Annot"),
            NameObject("/Subtype"): NameObject("/Redact"),
            NameObject("/Rect"): ArrayObject(
                [FloatObject(68), FloatObject(695), FloatObject(250), FloatObject(715)]
            ),
        }
    )
    writer.add_annotation(page_number=0, annotation=annotation)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def _export(data: bytes) -> dict:
    pages, *_, content = extract_pawls_tokens_from_pdf(data)
    return {"content": content, "pawls_file_content": pages, "labelled_text": [], "doc_labels": []}


def _run_redaction(data: bytes):
    enricher = PdfRedactionEnricher(environ={})
    export = _export(data)
    result = enricher.enrich_document(pdf_document(data), export)
    assert result["content"] == export["content"]  # flag, never rewrite
    return enricher, result


def test_box_over_extractable_text_is_leaky():
    enricher, result = _run_redaction(_pdf(_leaky))
    assert [(d.code, d.page) for d in enricher.diagnostics] == [("leaky_redaction", 0)]
    assert "SECRET" not in enricher.diagnostics[0].detail  # never echo the text
    (annotation,) = result["labelled_text"]
    assert annotation["annotationLabel"] == "LEAKY_REDACTION"
    assert annotation["rawText"] == "SECRET ACCOUNT 12345"


def test_proper_redaction_with_a_white_label_is_not_leaky():
    enricher, result = _run_redaction(_pdf(_properly_redacted))
    assert enricher.diagnostics == []
    assert result["labelled_text"] == []


def test_unapplied_redact_annotation_is_leaky():
    enricher, result = _run_redaction(_with_redact_annotation(_pdf(lambda pdf: None)))
    assert [d.code for d in enricher.diagnostics] == ["leaky_redaction"]
    assert "Unapplied /Redact" in enricher.diagnostics[0].detail
    assert result["labelled_text"][0]["rawText"].startswith("Visible preamble")


class _PlumberParser(BaseParser):
    def _parse_document_impl(self, document, **kwargs):
        return {"title": "", "page_count": 1, **_export(document.data)}


def test_leak_reaches_extraction_diagnostics_through_the_pipeline():
    data = _pdf(_leaky)
    result = run_pipeline(
        pdf_document(data),
        PipelineOptions(parser=f"{__name__}._PlumberParser", enrichers=["pdf_redaction"]),
    )
    assert [d.code for d in result.diagnostics] == ["leaky_redaction"]
    assert result.diagnostics[0].component == "pdf_redaction"


@pytest.mark.parametrize(
    "color, dark",
    [
        (None, True),
        (0, True),
        ((0.1,), True),
        ((0, 0, 0), True),
        ((1, 1, 1), False),
        ((0, 0, 0, 1), True),
        ((0, 0, 0, 0), False),
        ("pattern", False),
    ],
)
def test_is_dark(color, dark):
    assert _is_dark(color, 0.25) is dark


# --------------------------------------------------------------------------- #
# DOCX hidden content
# --------------------------------------------------------------------------- #
_W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'


def _docx(body: str, comments: str = "") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as package:
        package.writestr("[Content_Types].xml", "<Types/>")
        package.writestr(
            "word/document.xml", f"<w:document {_W}><w:body>{body}</w:body></w:document>"
        )
        if comments:
            package.writestr("word/comments.xml", f"<w:comments {_W}>{comments}</w:comments>")
    return buf.getvalue()


TRACKED = (
    "<w:p><w:r><w:t>The price is </w:t></w:r>"
    '<w:del w:id="1"><w:r><w:delText>$10</w:delText></w:r></w:del>'
    '<w:ins w:id="2"><w:r><w:t>$20</w:t></w:r></w:ins>'
    "<w:r><w:rPr><w:vanish/></w:rPr><w:t>hidden</w:t></w:r></w:p>"
)
COMMENT = '<w:comment w:id="0"><w:p><w:r><w:t>Check this</w:t></w:r></w:p></w:comment>'


def _document(data):
    return DocumentInput(data=data, filename="a.docx", mime_type=DOCX_MIME)


def test_scan_counts_tracked_changes_comments_and_hidden_runs():
    counts = scan_docx(_docx(TRACKED, COMMENT))
    assert counts == {"insertions": 1, "deletions": 1, "hidden_runs": 1, "comments": 1}


def test_docx_with_tracked_changes_is_flagged():
    enricher = DocxHiddenContentEnricher(environ={})
    export = {"content": "The price is $20", "labelled_text": [], "doc_labels": []}
    result = enricher.enrich_document(_document(_docx(TRACKED, COMMENT)), export)
    assert result["content"] == "The price is $20"
    assert result["doc_labels"] == ["HAS_TRACKED_CHANGES", "HAS_COMMENTS", "HAS_HIDDEN_TEXT"]
    (diagnostic,) = enricher.diagnostics
    assert diagnostic.code == "hidden_content"
    assert "1 comments" in diagnostic.detail and "1 deletions" in diagnostic.detail


def test_clean_docx_is_unchanged():
    enricher = DocxHiddenContentEnricher(environ={})
    export = {"content": "x", "labelled_text": [], "doc_labels": []}
    result = enricher.enrich_document(_document(_docx("<w:p/>")), export)
    assert result is export
    assert enricher.diagnostics == []


def test_unreadable_docx_raises_a_permanent_enrichment_error():
    with pytest.raises(DocumentEnrichmentError):
        DocxHiddenContentEnricher(environ={}).enrich_document(
            _document(b"not a zip"), {"content": "", "labelled_text": []}
        )


def test_vanish_switched_off_is_not_hidden():
    body = '<w:p><w:r><w:rPr><w:vanish w:val="0"/></w:rPr><w:t>shown</w:t></w:r></w:p>'
    assert scan_docx(_docx(body)) == {}
