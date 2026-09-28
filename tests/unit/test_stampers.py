"""Stampers (#2): embed a caller's token, read it back, never change content."""

import io
import os
import struct
import subprocess
import sys
import zipfile
import zlib
from pathlib import Path

import pytest
from pypdf import PdfReader, PdfWriter

from gremlins.core.document import DocumentInput
from gremlins.core.stamper import MAX_TOKEN_LENGTH, DocumentStampError, validate_token
from gremlins.stampers.docx_stamper import CUSTOM_PROPS_PART, ITEM_PART, DocxStamper
from gremlins.stampers.image_stamper import ImageStamper
from gremlins.stamping import get_stamper, read_stamp, stamp_document
from tests.unit.test_docxodus_parser import make_minimal_docx

SAMPLE_PDF = Path(__file__).parent.parent / "fixtures" / "sample.pdf"
TOKEN = "eyJleHBvcnQiOiI0MiJ9.c2lnbmF0dXJl"
DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def _pdf() -> DocumentInput:
    return DocumentInput(SAMPLE_PDF.read_bytes(), "a.pdf")


def _chars(data: bytes) -> list[tuple]:
    import pdfplumber

    with pdfplumber.open(io.BytesIO(data)) as pdf:
        return [
            (c["text"], round(c["x0"], 2), round(c["top"], 2)) for p in pdf.pages for c in p.chars
        ]


def _png(extra_chunks: bytes = b"") -> bytes:
    def chunk(kind: bytes, payload: bytes) -> bytes:
        crc = zlib.crc32(kind + payload) & 0xFFFFFFFF
        return struct.pack(">I", len(payload)) + kind + payload + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 0, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + extra_chunks
        + chunk(b"IDAT", zlib.compress(b"\x00\x7f"))
        + chunk(b"IEND", b"")
    )


def _jpeg() -> bytes:
    image = pytest.importorskip("PIL.Image")
    out = io.BytesIO()
    image.new("RGB", (4, 4), (200, 10, 10)).save(out, format="JPEG")
    return out.getvalue()


def _jpeg_scan(data: bytes) -> bytes:
    return data[data.index(b"\xff\xda") :]


# --------------------------------------------------------------------------- #
# Tokens and routing
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("token", ["", None, 42, "x" * (MAX_TOKEN_LENGTH + 1), "tab\there", "é"])
def test_bad_tokens_are_permanent_errors(token):
    with pytest.raises(DocumentStampError) as excinfo:
        validate_token(token)
    assert excinfo.value.is_transient is False


@pytest.mark.parametrize(
    ("filename", "expected"),
    [("a.pdf", "pdf"), ("a.docx", "docx"), ("a.png", "image"), ("a.jpg", "image")],
)
def test_stamper_is_routed_by_mime_type(filename, expected):
    assert get_stamper(DocumentInput(b"", filename))[0] == expected


def test_unsupported_type_is_rejected():
    with pytest.raises(DocumentStampError) as excinfo:
        stamp_document(DocumentInput(b"hi", "a.txt"), TOKEN)
    assert excinfo.value.code == "unsupported"


def test_named_stamper_must_handle_the_type():
    with pytest.raises(DocumentStampError, match="does not handle"):
        stamp_document(_pdf(), TOKEN, stamper="docx")


# --------------------------------------------------------------------------- #
# PDF
# --------------------------------------------------------------------------- #
def test_pdf_stamp_is_an_incremental_update_that_keeps_the_text_layer():
    original = _pdf()
    stamped = stamp_document(original, TOKEN)
    assert stamped.data.startswith(original.data)
    assert stamped.mime_type == "application/pdf" and stamped.filename == "a.pdf"
    assert read_stamp(stamped) == TOKEN
    assert _chars(stamped.data) == _chars(original.data)

    reader = PdfReader(io.BytesIO(stamped.data))
    xmp = reader.trailer["/Root"]["/Metadata"].get_object().get_data()
    assert b"<gremlins:stamp>" + TOKEN.encode() + b"</gremlins:stamp>" in xmp
    assert reader.metadata["/GremlinsStamp"] == TOKEN


def test_pdf_xmp_stamp_merges_into_existing_metadata():
    writer = PdfWriter(clone_from=PdfReader(SAMPLE_PDF))
    writer.xmp_metadata = None
    out = io.BytesIO()
    writer.write(out)
    base = DocumentInput(out.getvalue(), "a.pdf")
    once = stamp_document(base, "first")
    reader = PdfReader(io.BytesIO(once.data))
    stream = reader.trailer["/Root"]["/Metadata"].get_object()
    # Add unrelated XMP next to the stamp and restamp: it must survive.
    packet = stream.get_data().replace(
        b"</rdf:RDF>",
        b'<rdf:Description rdf:about="" xmlns:dc="dc">keep</rdf:Description></rdf:RDF>',
    )
    writer = PdfWriter(clone_from=reader)
    writer._root_object["/Metadata"].get_object().set_data(packet)
    out = io.BytesIO()
    writer.write(out)
    twice = stamp_document(DocumentInput(out.getvalue(), "a.pdf"), "second")
    xmp = PdfReader(io.BytesIO(twice.data)).trailer["/Root"]["/Metadata"].get_object().get_data()
    assert b"keep" in xmp
    assert xmp.count(b"<gremlins:stamp>") == 1
    assert read_stamp(twice) == "second"


@pytest.mark.parametrize("mark", ["banner", "diagonal"])
def test_pdf_visible_marks_are_annotations_not_text(mark):
    original = _pdf()
    stamped = stamp_document(original, TOKEN, visible_mark=mark, visible_text="Produced to (Acme)")
    assert _chars(stamped.data) == _chars(original.data)
    reader = PdfReader(io.BytesIO(stamped.data))
    for page in reader.pages:
        annots = [a.get_object() for a in page.get("/Annots", [])]
        assert any(a["/Subtype"] == "/Stamp" and a.get("/GremlinsStamp") for a in annots)


def test_pdf_invisible_text_is_opt_in_and_extractable():
    original = _pdf()
    stamped = stamp_document(original, TOKEN, invisible_text=True)
    with __import__("pdfplumber").open(io.BytesIO(stamped.data)) as pdf:
        assert TOKEN in pdf.pages[0].extract_text()
    assert len(_chars(stamped.data)) > len(_chars(original.data))


def test_pdf_restamp_replaces_the_previous_stamp_entirely():
    first = stamp_document(
        _pdf(), "first-token", invisible_text=True, visible_mark="banner", visible_text="A"
    )
    second = stamp_document(first, "second-token")
    assert read_stamp(second) == "second-token"
    assert b"first-token" not in second.data
    assert _chars(second.data) == _chars(_pdf().data)
    for page in PdfReader(io.BytesIO(second.data)).pages:
        assert not any(a.get_object().get("/GremlinsStamp") for a in page.get("/Annots", []))


def test_pdf_unstamped_reads_none_and_encrypted_is_rejected():
    assert read_stamp(_pdf()) is None
    writer = PdfWriter(clone_from=PdfReader(SAMPLE_PDF))
    writer.encrypt("secret")
    out = io.BytesIO()
    writer.write(out)
    with pytest.raises(DocumentStampError) as excinfo:
        stamp_document(DocumentInput(out.getvalue(), "a.pdf"), TOKEN)
    assert excinfo.value.code == "encrypted" and excinfo.value.is_transient is False


def test_pdf_corrupt_input_is_a_permanent_error():
    with pytest.raises(DocumentStampError) as excinfo:
        stamp_document(DocumentInput(b"not a pdf", "a.pdf"), TOKEN)
    assert excinfo.value.code == "corrupt"


def test_visible_mark_needs_text_and_a_known_kind():
    with pytest.raises(DocumentStampError, match="needs visible_text"):
        stamp_document(_pdf(), TOKEN, visible_mark="banner")
    with pytest.raises(DocumentStampError, match="must be one of"):
        stamp_document(_pdf(), TOKEN, visible_mark="neon", visible_text="x")
    with pytest.raises(DocumentStampError, match="must be a bool"):
        stamp_document(_pdf(), TOKEN, invisible_text="false")
    with pytest.raises(DocumentStampError, match="must be a str"):
        stamp_document(_pdf(), TOKEN, visible_mark="banner", visible_text=123)


def test_stamps_are_deterministic_across_processes(tmp_path):
    """Same bytes, token and options give the same output in fresh interpreters."""
    docx = tmp_path / "a.docx"
    docx.write_bytes(make_minimal_docx())
    script = (
        "import hashlib, sys\n"
        "from gremlins.core.document import DocumentInput\n"
        "from gremlins.stamping import stamp_document\n"
        "for path in sys.argv[1:]:\n"
        "    doc = DocumentInput.from_path(path)\n"
        "    out = stamp_document(doc, 'tok', **({'visible_mark': 'diagonal',"
        " 'visible_text': 'Produced', 'invisible_text': True} if path.endswith('.pdf') else {}))\n"
        "    print(hashlib.sha256(out.data).hexdigest())\n"
    )
    digests = set()
    for seed in ("1", "2"):
        env = {**os.environ, "PYTHONHASHSEED": seed}
        result = subprocess.run(
            [sys.executable, "-c", script, str(SAMPLE_PDF), str(docx)],
            capture_output=True,
            text=True,
            check=True,
            env=env,
        )
        digests.add(result.stdout)
    assert len(digests) == 1


# --------------------------------------------------------------------------- #
# DOCX
# --------------------------------------------------------------------------- #
def _members(data: bytes) -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(data)) as package:
        return {name: package.read(name) for name in package.namelist()}


def test_docx_stamp_adds_parts_and_keeps_existing_content():
    original = DocumentInput(make_minimal_docx(), "a.docx")
    stamped = stamp_document(original, "a<b&c>")
    assert stamped.mime_type == DOCX_MIME
    assert read_stamp(stamped) == "a<b&c>"
    before, after = _members(original.data), _members(stamped.data)
    assert after["word/document.xml"] == before["word/document.xml"]
    assert list(after)[: len(before)] == list(before)  # original order kept
    assert ITEM_PART in after and CUSTOM_PROPS_PART in after
    assert b"customXml" in after["word/_rels/document.xml.rels"]
    assert b"custom-properties" in after["_rels/.rels"]
    assert b'PartName="/docProps/custom.xml"' in after["[Content_Types].xml"]
    assert b"a&lt;b&amp;c&gt;" in after[CUSTOM_PROPS_PART]


def test_docx_restamp_replaces_and_merges_existing_custom_properties():
    base = make_minimal_docx()
    stamped = DocxStamper().stamp(DocumentInput(base, "a.docx"), "first")
    # Give the custom properties part another property, then restamp.
    members = _members(stamped.data)
    members[CUSTOM_PROPS_PART] = members[CUSTOM_PROPS_PART].replace(
        b"</Properties>",
        b'<property fmtid="{D5CDD505-2E9C-101B-9397-08002B2CF9AE}" pid="7" name="Client">'
        b"<vt:lpwstr>X</vt:lpwstr></property></Properties>",
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as package:
        for name, data in members.items():
            package.writestr(name, data)
    restamped = DocxStamper().stamp(DocumentInput(buf.getvalue(), "a.docx"), "second")
    after = _members(restamped.data)
    assert read_stamp(restamped) == "second"
    assert b"first" not in b"".join(after.values())
    props = after[CUSTOM_PROPS_PART]
    assert props.count(b'name="GremlinsStamp"') == 1 and b'name="Client"' in props
    assert b'pid="8"' in props
    assert after["[Content_Types].xml"].count(b"/docProps/custom.xml") == 1
    assert after["word/_rels/document.xml.rels"].count(b"rIdGremlinsStamp") == 1


def test_docx_read_falls_back_to_the_custom_property():
    stamped = _members(stamp_document(DocumentInput(make_minimal_docx(), "a.docx"), "tok").data)
    del stamped[ITEM_PART]
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as package:
        for name, data in stamped.items():
            package.writestr(name, data)
    assert read_stamp(DocumentInput(buf.getvalue(), "a.docx")) == "tok"


def test_docx_rejects_visible_marks_and_corrupt_input():
    doc = DocumentInput(make_minimal_docx(), "a.docx")
    with pytest.raises(DocumentStampError) as excinfo:
        stamp_document(doc, TOKEN, visible_mark="banner", visible_text="x")
    assert excinfo.value.code == "unsupported"
    with pytest.raises(DocumentStampError) as excinfo:
        stamp_document(DocumentInput(b"PK nope", "a.docx"), TOKEN)
    assert excinfo.value.code == "corrupt"
    assert read_stamp(doc) is None


# --------------------------------------------------------------------------- #
# Images
# --------------------------------------------------------------------------- #
def test_png_stamp_keeps_pixel_chunks_and_replaces_on_restamp():
    original = _png()
    stamped = stamp_document(DocumentInput(original, "a.png"), TOKEN)
    assert read_stamp(stamped) == TOKEN
    idat_start = original.index(b"IDAT") - 4
    assert stamped.data.endswith(original[idat_start:])
    restamped = ImageStamper().stamp(stamped, "second")
    assert read_stamp(restamped) == "second"
    assert TOKEN.encode() not in restamped.data
    assert restamped.data.count(b"GremlinsStamp") == 1


def test_jpeg_stamp_keeps_scan_data_and_merges_xmp():
    original = _jpeg()
    stamped = stamp_document(DocumentInput(original, "a.jpg"), TOKEN)
    assert read_stamp(stamped) == TOKEN
    assert _jpeg_scan(stamped.data) == _jpeg_scan(original)
    assert stamped.data[2:4] == b"\xff\xe0"  # JFIF still first
    restamped = stamp_document(stamped, "second")
    assert read_stamp(restamped) == "second"
    assert restamped.data.count(b"http://ns.adobe.com/xap/1.0/") == 1
    assert _jpeg_scan(restamped.data) == _jpeg_scan(original)


def test_image_corrupt_input_and_unstamped_read():
    assert read_stamp(DocumentInput(_png(), "a.png")) is None
    with pytest.raises(DocumentStampError) as excinfo:
        stamp_document(DocumentInput(b"\x89PNG\r\n\x1a\nbroken", "a.png"), TOKEN)
    assert excinfo.value.code == "corrupt"
    with pytest.raises(DocumentStampError):
        stamp_document(DocumentInput(b"not a jpeg", "a.jpg"), TOKEN)


@pytest.mark.parametrize("compress", [False, True])
def test_pdf_first_stamp_merges_into_an_existing_xmp_packet(compress):
    """Incremental update of an existing (possibly compressed) XMP stream."""
    from pypdf.generic import DecodedStreamObject, NameObject

    writer = PdfWriter(clone_from=PdfReader(SAMPLE_PDF))
    stream = DecodedStreamObject()
    stream[NameObject("/Type")] = NameObject("/Metadata")
    stream[NameObject("/Subtype")] = NameObject("/XML")
    stream.set_data(
        b'<x:xmpmeta xmlns:x="adobe:ns:meta/">'
        b'<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
        b'<rdf:Description rdf:about="" xmlns:dc="dc">original</rdf:Description>'
        b"</rdf:RDF></x:xmpmeta>"
    )
    if compress:
        stream = stream.flate_encode()
    writer._root_object[NameObject("/Metadata")] = writer._add_object(stream)
    out = io.BytesIO()
    writer.write(out)
    original = out.getvalue()

    stamped = stamp_document(DocumentInput(original, "a.pdf"), TOKEN).data
    assert stamped.startswith(original)
    xmp = PdfReader(io.BytesIO(stamped)).trailer["/Root"]["/Metadata"].get_object().get_data()
    assert b"original" in xmp
    assert b"<gremlins:stamp>" + TOKEN.encode() + b"</gremlins:stamp>" in xmp
