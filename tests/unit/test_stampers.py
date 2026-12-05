"""Stampers (#2): embed a caller's token, read it back, never change content."""

import io
import os
import struct
import subprocess
import sys
import zipfile
import zlib
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest
from pypdf import PdfReader, PdfWriter
from pypdf.generic import RectangleObject

from doc_chipper.core.document import DocumentInput
from doc_chipper.core.stamper import (
    MAX_TOKEN_LENGTH,
    STAMP_NAMESPACE,
    DocumentStampError,
    validate_token,
)
from doc_chipper.stampers import _xml, _xmp, docx_stamper
from doc_chipper.stampers.docx_stamper import CUSTOM_PROPS_PART, ITEM_PART, DocxStamper
from doc_chipper.stampers.image_stamper import ImageStamper
from doc_chipper.stamping import get_stamper, read_stamp, stamp_document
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
    assert b"<docchipper:stamp>" + TOKEN.encode() + b"</docchipper:stamp>" in xmp
    assert reader.metadata["/DocChipperStamp"] == TOKEN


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
    assert xmp.count(b"<docchipper:stamp>") == 1
    assert read_stamp(twice) == "second"


@pytest.mark.parametrize("mark", ["banner", "diagonal"])
def test_pdf_visible_marks_are_annotations_not_text(mark):
    original = _pdf()
    stamped = stamp_document(original, TOKEN, visible_mark=mark, visible_text="Produced to (Acme)")
    assert _chars(stamped.data) == _chars(original.data)
    reader = PdfReader(io.BytesIO(stamped.data))
    for page in reader.pages:
        annots = [a.get_object() for a in page.get("/Annots", [])]
        assert any(a["/Subtype"] == "/Stamp" and a.get("/DocChipperStamp") for a in annots)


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
        assert not any(a.get_object().get("/DocChipperStamp") for a in page.get("/Annots", []))


@pytest.mark.parametrize("invisible", [False, True])
def test_pdf_recovers_and_removes_page_marks_after_metadata_stripping(invisible):
    first = stamp_document(
        _pdf(), "first-token", invisible_text=invisible, visible_mark="banner", visible_text="A"
    )
    writer = PdfWriter(clone_from=PdfReader(io.BytesIO(first.data)))
    writer.metadata = None
    writer.xmp_metadata = None
    out = io.BytesIO()
    writer.write(out)
    stripped = DocumentInput(out.getvalue(), "a.pdf")
    assert read_stamp(stripped) == ("first-token" if invisible else None)
    second = stamp_document(stripped, "second-token")
    assert read_stamp(second) == "second-token"
    assert b"first-token" not in second.data
    assert _chars(second.data) == _chars(_pdf().data)
    for page in PdfReader(io.BytesIO(second.data)).pages:
        assert not any(a.get_object().get("/DocChipperStamp") for a in page.get("/Annots", []))


@pytest.mark.parametrize("mark", ["banner", "diagonal"])
def test_pdf_visible_marks_render_inside_cropbox(mark):
    from pdf2image import convert_from_bytes

    writer = PdfWriter()
    page = writer.add_blank_page(612, 792)
    page.cropbox = RectangleObject((40, 40, 572, 752))
    out = io.BytesIO()
    writer.write(out)
    original = out.getvalue()
    stamped = stamp_document(
        DocumentInput(original, "a.pdf"), TOKEN, visible_mark=mark, visible_text="Produced to Acme"
    )
    before = convert_from_bytes(original, dpi=72, use_cropbox=True)[0]
    after = convert_from_bytes(stamped.data, dpi=72, use_cropbox=True)[0]
    assert after.tobytes() != before.tobytes()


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
        "from doc_chipper.core.document import DocumentInput\n"
        "from doc_chipper.stamping import stamp_document\n"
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


def _package(members: dict[str, bytes]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as package:
        for name, data in members.items():
            package.writestr(name, data)
    return out.getvalue()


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
    assert props.count(b'name="DocChipperStamp"') == 1 and b'name="Client"' in props
    assert b'pid="8"' in props
    assert after["[Content_Types].xml"].count(b"/docProps/custom.xml") == 1
    assert after["word/_rels/document.xml.rels"].count(b"rIdDocChipperStamp") == 1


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


def test_docx_renamed_stamp_parts_are_read_and_replaced():
    stamped = stamp_document(DocumentInput(make_minimal_docx(), "a.docx"), "first-token")
    members = _members(stamped.data)
    # Office re-saves rename custom XML parts and relationship ids. Keep a second
    # unrelated custom XML part to check that discovery does not overwrite it.
    renames = {
        b"docChipperStamp.xml": b"item2.xml",
        b"docChipperStampProps.xml": b"itemProps2.xml",
        b"rIdDocChipperStamp": b"rId42",
    }
    renamed = {}
    for name, data in members.items():
        for old, new in renames.items():
            name = name.replace(old.decode(), new.decode())
            data = data.replace(old, new)
        renamed[name] = data
    renamed["customXml/item1.xml"] = b'<unrelated xmlns="urn:other">keep</unrelated>'
    # Custom properties can be stripped or truncated; the XML part is authoritative.
    renamed[CUSTOM_PROPS_PART] = renamed[CUSTOM_PROPS_PART].replace(b"first-token", b"truncated")
    original = DocumentInput(_package(renamed), "a.docx")
    assert read_stamp(original) == "first-token"
    second = stamp_document(original, "second-token")
    after = _members(second.data)
    assert read_stamp(second) == "second-token"
    assert not any(b"first-token" in data for data in after.values())
    assert after["customXml/item1.xml"] == renamed["customXml/item1.xml"]
    assert after["word/document.xml"] == members["word/document.xml"]


@pytest.mark.parametrize("encoding", ["utf-8", "utf-16"])
def test_docx_package_xml_handles_namespace_aliases_and_encodings(encoding):
    stamped = stamp_document(DocumentInput(make_minimal_docx(), "a.docx"), "first-token")
    members = _members(stamped.data)
    members[CUSTOM_PROPS_PART] = members[CUSTOM_PROPS_PART].replace(
        b"</Properties>",
        b'<property pid="7" name="Client"><vt:lpwstr>keep</vt:lpwstr></property></Properties>',
    )
    for name in (
        "[Content_Types].xml",
        "_rels/.rels",
        "word/_rels/document.xml.rels",
        CUSTOM_PROPS_PART,
    ):
        members[name] = ET.tostring(ET.fromstring(members[name]), encoding=encoding)
    members[ITEM_PART] = ET.tostring(ET.fromstring(members[ITEM_PART]), encoding=encoding)
    # Exercise the custom-property fallback independently of the custom XML part.
    without_item = {name: data for name, data in members.items() if name != ITEM_PART}
    assert read_stamp(DocumentInput(_package(without_item), "a.docx")) == "first-token"
    second = stamp_document(DocumentInput(_package(members), "a.docx"), "second-token")
    after = _members(second.data)
    for name, data in after.items():
        if name.endswith((".xml", ".rels")):
            ET.fromstring(data)
    props = ET.fromstring(after[CUSTOM_PROPS_PART])
    assert [p[0].text for p in props if p.get("name") == "Client"] == ["keep"]
    assert [p[0].text for p in props if p.get("name") == "DocChipperStamp"] == ["second-token"]
    assert read_stamp(second) == "second-token"


def test_docx_existing_custom_property_type_prefix_is_preserved():
    stamped = stamp_document(DocumentInput(make_minimal_docx(), "a.docx"), TOKEN)
    members = _members(stamped.data)
    members[CUSTOM_PROPS_PART] = (
        members[CUSTOM_PROPS_PART]
        .replace(b"xmlns:vt=", b"xmlns:v=")
        .replace(b"vt:lpwstr", b"v:lpwstr")
    )
    second = stamp_document(DocumentInput(_package(members), "a.docx"), "second-token")
    props = ET.fromstring(_members(second.data)[CUSTOM_PROPS_PART])
    assert props[0][0].text == "second-token"


@pytest.mark.parametrize("operation", ["stamp", "read"])
@pytest.mark.parametrize("limit", ["MAX_PART_BYTES", "MAX_TOTAL_BYTES", "MAX_MEMBERS"])
def test_docx_rejects_archive_limits_before_decompression(monkeypatch, operation, limit):
    members = _members(make_minimal_docx())
    members["word/media/padding.bin"] = b"0" * 4096
    data = _package(members)
    value = {"MAX_PART_BYTES": 4095, "MAX_TOTAL_BYTES": 4096, "MAX_MEMBERS": 1}[limit]
    monkeypatch.setattr(docx_stamper, limit, value, raising=False)

    def no_decompression(*args, **kwargs):
        pytest.fail("Oversized DOCX must be rejected before opening any member")

    monkeypatch.setattr(zipfile.ZipFile, "open", no_decompression)
    document = DocumentInput(data, "a.docx")
    with pytest.raises(DocumentStampError, match="limit") as excinfo:
        if operation == "stamp":
            stamp_document(document, TOKEN)
        else:
            read_stamp(document)
    assert excinfo.value.is_transient is False


def test_docx_copies_unchanged_members_with_bounded_reads(monkeypatch):
    members = _members(make_minimal_docx())
    members["word/media/padding.bin"] = b"0" * (256 * 1024)
    data = _package(members)
    original_read = zipfile.ZipExtFile.read

    def bounded_read(member, size=-1):
        if member.name == "word/media/padding.bin":
            assert 0 < size <= 64 * 1024, "Unchanged parts must be copied in bounded chunks"
        return original_read(member, size)

    with monkeypatch.context() as patch:
        patch.setattr(zipfile.ZipExtFile, "read", bounded_read)
        stamped = stamp_document(DocumentInput(data, "a.docx"), TOKEN)
    assert _members(stamped.data)["word/media/padding.bin"] == members["word/media/padding.bin"]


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
    assert restamped.data.count(b"DocChipperStamp") == 1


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
    assert b"<docchipper:stamp>" + TOKEN.encode() + b"</docchipper:stamp>" in xmp


@pytest.mark.parametrize("filename", ["a.pdf", "a.jpg"])
def test_restamp_replaces_xmp_after_attribute_whitespace_changes(filename):
    original = _pdf().data if filename.endswith("pdf") else _jpeg()
    first = stamp_document(DocumentInput(original, filename), "recipient-A")
    old, new = b'rdf:about="" xmlns:docchipper', b'rdf:about=""\nxmlns:docchipper'
    if filename.endswith("pdf"):
        writer = PdfWriter(clone_from=PdfReader(io.BytesIO(first.data)))
        stream = writer._root_object["/Metadata"].get_object()
        packet = stream.get_data()
        assert old in packet
        stream.set_data(packet.replace(old, new))
        out = io.BytesIO()
        writer.write(out)
        rewritten = out.getvalue()
    else:
        assert old in first.data
        rewritten = first.data.replace(old, new)  # APP1 segment length stays the same.
    second = stamp_document(DocumentInput(rewritten, filename), "recipient-B")
    assert read_stamp(second) == "recipient-B"
    assert b"recipient-A" not in second.data


@pytest.mark.parametrize("attribute", [False, True])
def test_xmp_namespace_aliases_preserve_unrelated_properties(attribute):
    prop = 'g:stamp="recipient-A"' if attribute else ""
    child = "" if attribute else "<g:stamp>recipient-A</g:stamp>"
    packet = (
        '<x:xmpmeta xmlns:x="adobe:ns:meta/">'
        '<r:RDF xmlns:r="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
        f'<r:Description r:about="" xmlns:g="{STAMP_NAMESPACE}" {prop} '
        'xmlns:dc="http://purl.org/dc/elements/1.1/" dc:format="application/pdf">'
        f"{child}<dc:title>keep</dc:title>"
        '<dc:relation><r:Description r:about="urn:related"/></dc:relation>'
        "</r:Description></r:RDF></x:xmpmeta>"
    ).encode()
    assert _xmp.read_stamp(packet) == "recipient-A"
    stamped = _xmp.with_stamp(packet, "recipient-B")
    assert _xmp.read_stamp(stamped) == "recipient-B"
    assert b"recipient-A" not in stamped
    root = ET.fromstring(stamped)
    description = root.find(".//{http://www.w3.org/1999/02/22-rdf-syntax-ns#}Description")
    assert description.get("{http://purl.org/dc/elements/1.1/}format") == "application/pdf"
    assert description.find("{http://purl.org/dc/elements/1.1/}title").text == "keep"
    related = description.find(
        "{http://purl.org/dc/elements/1.1/}relation/"
        "{http://www.w3.org/1999/02/22-rdf-syntax-ns#}Description"
    )
    assert related is not None
    assert related.get("{http://www.w3.org/1999/02/22-rdf-syntax-ns#}about") == "urn:related"


@pytest.mark.parametrize("encoding", ["utf-8", "utf-16"])
@pytest.mark.parametrize("format", ["xmp", "docx"])
def test_stamp_metadata_rejects_dtds(encoding, format):
    xml = '<!DOCTYPE root [<!ENTITY token "secret">]><root>&token;</root>'
    data = xml.encode(encoding)
    with pytest.raises(DocumentStampError) as excinfo:
        if format == "xmp":
            _xmp.with_stamp(data, TOKEN)
        else:
            members = _members(make_minimal_docx())
            members["_rels/.rels"] = data
            stamp_document(DocumentInput(_package(members), "a.docx"), TOKEN)
    assert excinfo.value.is_transient is False and excinfo.value.code == "unsupported"


@pytest.mark.parametrize("format", ["xmp", "docx"])
def test_stamp_metadata_size_is_bounded(monkeypatch, format):
    monkeypatch.setattr(_xml, "MAX_XML_BYTES", 128)
    with pytest.raises(DocumentStampError, match="limit") as excinfo:
        if format == "xmp":
            _xmp.with_stamp(b" " * 129, TOKEN)
        else:
            stamp_document(DocumentInput(make_minimal_docx(), "a.docx"), TOKEN)
    assert excinfo.value.is_transient is False
