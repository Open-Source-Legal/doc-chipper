"""G3 expanders: ZIP and RFC 822 email, and the pipeline's expand stage."""

import io
import zipfile
from email.message import EmailMessage

import pytest

from doc_chipper.core.document import DocumentInput
from doc_chipper.core.exceptions import ComponentNotFoundError, DocumentParsingError
from doc_chipper.expanders.email_expander import EmailExpander, html_to_text
from doc_chipper.expanders.zip_expander import ZipExpander
from doc_chipper.options import PipelineOptions
from doc_chipper.pipeline import run_pipeline
from doc_chipper.policy import component_kinds
from doc_chipper.registry import ComponentKind
from tests.helpers import make_test_pdf

PARAGRAPHS = {"text": {"chunkers": [{"name": "paragraph"}]}}


def _zip(members: dict[str, bytes], encrypted: tuple[str, ...] = ()) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        for name, data in members.items():
            archive.writestr(name, data)
    raw = bytearray(buf.getvalue())
    # zipfile cannot write encrypted members; set the "encrypted" flag in the
    # central directory entry, which is what readers consult.
    for name in encrypted:
        entry = raw.find(b"PK\x01\x02")
        while entry != -1:
            name_length = int.from_bytes(raw[entry + 28 : entry + 30], "little")
            if raw[entry + 46 : entry + 46 + name_length] == name.encode():
                raw[entry + 8] |= 0x1
                break
            entry = raw.find(b"PK\x01\x02", entry + 4)
    return bytes(raw)


def _zip_doc(data: bytes) -> DocumentInput:
    return DocumentInput(data=data, filename="bundle.zip")


def _email(html_only: bool = False) -> bytes:
    message = EmailMessage()
    message["From"] = "Alice <alice@example.com>"
    message["To"] = "bob@example.com"
    message["Subject"] = "Signed agreement"
    message["Date"] = "Mon, 27 Sep 2026 09:00:00 +0000"
    if html_only:
        message.set_content(
            "<html><body><p>Please find</p><p>the agreement.</p></body></html>", subtype="html"
        )
    else:
        message.set_content("Please find the agreement attached.\n\nRegards, Alice")
    message.add_attachment(
        make_test_pdf(1), maintype="application", subtype="pdf", filename="msa.pdf"
    )
    forwarded = EmailMessage()
    forwarded["Subject"] = "Earlier draft"
    forwarded.set_content("Draft text.")
    message.add_attachment(forwarded)
    return message.as_bytes()


# --------------------------------------------------------------------------- #
# ZIP
# --------------------------------------------------------------------------- #
def test_zip_members_become_children():
    data = _zip({"a.txt": b"alpha", "docs/b.pdf": make_test_pdf(1), "__MACOSX/._a.txt": b"x"})
    expander = ZipExpander(environ={})
    expansion = expander.expand(_zip_doc(data))
    assert [c.filename for c in expansion.children] == ["a.txt", "b.pdf"]
    assert expansion.children[1].mime_type == "application/pdf"
    assert expansion.children[1].metadata == {"container_path": "docs/b.pdf"}
    assert expansion.body is None
    assert expansion.record["members"] == [
        {"path": "a.txt", "size": 5, "child": 0},
        {"path": "docs/b.pdf", "size": len(make_test_pdf(1)), "child": 1},
    ]
    assert expander.diagnostics == []


def test_zip_encrypted_members_are_reported_and_skipped():
    expander = ZipExpander(environ={})
    expansion = expander.expand(
        _zip_doc(_zip({"a.txt": b"a", "s.txt": b"s"}, encrypted=("s.txt",)))
    )
    assert [c.filename for c in expansion.children] == ["a.txt"]
    assert expansion.record["members"][1]["skipped"] == "encrypted"
    assert [d.code for d in expander.diagnostics] == ["encrypted"]


@pytest.mark.parametrize(
    "settings, kept",
    [({"max_children": 2}, ["a", "b"]), ({"max_total_bytes": 7}, ["a", "b"])],
)
def test_zip_limits(settings, kept):
    expander = ZipExpander(component_settings=settings, environ={})
    expansion = expander.expand(_zip_doc(_zip({"a": b"123", "b": b"456", "c": b"789"})))
    assert [c.filename for c in expansion.children] == kept
    assert expansion.record["members"][2]["skipped"] == "limit"
    assert [d.code for d in expander.diagnostics] == ["partial"]


def test_corrupt_zip():
    with pytest.raises(DocumentParsingError) as excinfo:
        ZipExpander(environ={}).expand(_zip_doc(b"PK\x03\x04 not really"))
    assert excinfo.value.code == "corrupt"


# --------------------------------------------------------------------------- #
# Email
# --------------------------------------------------------------------------- #
def test_email_headers_body_and_attachments():
    expansion = EmailExpander(environ={}).expand(DocumentInput(data=_email(), filename="m.eml"))
    record = expansion.record
    assert record["from"] == "Alice <alice@example.com>"
    assert record["subject"] == "Signed agreement"
    assert [a["filename"] for a in record["attachments"]] == ["msa.pdf", "attachment-2"]
    assert expansion.body.mime_type == "text/plain"
    assert expansion.body.text().startswith("Please find the agreement attached.")
    assert expansion.body.title == "Signed agreement"
    pdf, forwarded = expansion.children
    assert pdf.mime_type == "application/pdf" and pdf.data.startswith(b"%PDF")
    assert forwarded.mime_type == "message/rfc822"
    assert b"Earlier draft" in forwarded.data


def test_html_only_email_body_becomes_text():
    expansion = EmailExpander(environ={}).expand(
        DocumentInput(data=_email(html_only=True), filename="m.eml")
    )
    assert expansion.body.text() == "Please find\nthe agreement."


def test_html_to_text_drops_scripts():
    assert html_to_text("<p>a</p><script>x()</script><p>b &amp; c</p>") == "a\nb & c"


def test_not_an_email():
    with pytest.raises(DocumentParsingError) as excinfo:
        EmailExpander(environ={}).expand(DocumentInput(data=b"", filename="m.eml"))
    assert excinfo.value.code == "corrupt"


# --------------------------------------------------------------------------- #
# Pipeline
# --------------------------------------------------------------------------- #
def test_container_without_body_returns_children_and_an_empty_export():
    data = _zip({"a.txt": b"alpha"})
    result = run_pipeline(_zip_doc(data), PipelineOptions(expander="zip"))
    assert result.expanded_by == "zip"
    assert result.parser == ""
    assert result.export["content"] == "" and result.export["page_count"] == 0
    assert [c.filename for c in result.children] == ["a.txt"]
    assert result.record["type"] == "zip"
    assert result.provenance.components["expander"].startswith("zip=")
    assert "expand" in result.timings


def test_email_body_is_parsed_as_the_container_export():
    result = run_pipeline(
        DocumentInput(data=_email(), filename="m.eml"),
        PipelineOptions(expander="email", settings=PARAGRAPHS),
    )
    assert result.parser == "text"
    assert result.export["content"].startswith("Please find the agreement attached.")
    assert len(result.export["labelled_text"]) == 2
    assert result.record["subject"] == "Signed agreement"
    assert len(result.children) == 2
    # The caller recurses: a child extracts like any document.
    child = run_pipeline(result.children[1], PipelineOptions(expander="email", settings=PARAGRAPHS))
    assert child.export["content"].strip() == "Draft text."


def test_expander_that_does_not_apply_is_skipped():
    result = run_pipeline(
        DocumentInput(data=b"plain", filename="a.txt"),
        PipelineOptions(expander="zip", settings=PARAGRAPHS),
    )
    assert result.expanded_by is None and result.children == []
    assert result.export["content"] == "plain"


def test_policy_resolves_expanders():
    kinds = component_kinds(PipelineOptions.from_dict({"expander": "zip"}))
    assert kinds["zip"] is ComponentKind.EXPANDER
    with pytest.raises(ComponentNotFoundError):
        component_kinds(PipelineOptions.from_dict({"expander": "tar"}))


def test_damaged_zip_member_is_skipped_not_fatal():
    raw = bytearray(_zip({"good.txt": b"fine", "bad.txt": b"will be damaged"}))
    offset = raw.find(b"will be damaged")
    raw[offset] ^= 0xFF  # CRC mismatch on read
    expander = ZipExpander(environ={})
    expansion = expander.expand(_zip_doc(bytes(raw)))
    assert [c.filename for c in expansion.children] == ["good.txt"]
    assert expansion.record["members"][1]["skipped"] == "corrupt"
    assert [d.code for d in expander.diagnostics] == ["corrupt"]


def test_email_with_unknown_charset_and_hostile_filename():
    raw = (
        b"From: a@example.com\r\nSubject: s\r\nMIME-Version: 1.0\r\n"
        b'Content-Type: multipart/mixed; boundary="B"\r\n\r\n'
        b'--B\r\nContent-Type: text/plain; charset="x-bogus"\r\n\r\nHello there\r\n'
        b"--B\r\nContent-Type: application/octet-stream\r\n"
        b'Content-Disposition: attachment; filename="../../etc/passwd"\r\n\r\nxx\r\n--B--\r\n'
    )
    expansion = EmailExpander(environ={}).expand(DocumentInput(data=raw, filename="m.eml"))
    assert expansion.body.text().strip() == "Hello there"
    assert [c.filename for c in expansion.children] == ["passwd"]
