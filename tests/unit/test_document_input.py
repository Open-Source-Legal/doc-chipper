"""Tests for DocumentInput, guess_mime_type and FileTypeEnum MIME mapping."""

import dataclasses

import pytest

from doc_chipper.constants import OCTET_STREAM_MIME_TYPE
from doc_chipper.core.document import DocumentInput, guess_mime_type
from doc_chipper.core.file_types import (
    FILE_TYPE_TO_MIME,
    LEGACY_MIME_ALIASES,
    MIME_TO_FILE_TYPE,
    FileTypeEnum,
)

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


class TestGuessMimeType:
    @pytest.mark.parametrize(
        ("filename", "expected"),
        [
            ("notes.md", "text/markdown"),
            ("NOTES.MD", "text/markdown"),
            ("readme.markdown", "text/markdown"),
            ("corpus.caml", "text/markdown"),
            ("contract.docx", DOCX_MIME),
            ("contract.pdf", "application/pdf"),
            ("contract.PDF", "application/pdf"),
            ("plain.txt", "text/plain"),
            ("blob.unknownext", OCTET_STREAM_MIME_TYPE),
            ("no_extension", OCTET_STREAM_MIME_TYPE),
            ("", OCTET_STREAM_MIME_TYPE),
        ],
    )
    def test_guess(self, filename, expected):
        assert guess_mime_type(filename) == expected

    def test_octet_stream_constant(self):
        assert OCTET_STREAM_MIME_TYPE == "application/octet-stream"

    def test_none_filename(self):
        assert guess_mime_type(None) == OCTET_STREAM_MIME_TYPE  # type: ignore[arg-type]


class TestDocumentInput:
    def test_mime_inferred_from_filename(self):
        doc = DocumentInput(data=b"# hi", filename="a.md")
        assert doc.mime_type == "text/markdown"
        assert doc.file_type is FileTypeEnum.MD

    def test_explicit_mime_not_overridden(self):
        doc = DocumentInput(data=b"x", filename="a.md", mime_type="application/pdf")
        assert doc.mime_type == "application/pdf"
        assert doc.file_type is FileTypeEnum.PDF

    def test_defaults(self):
        doc = DocumentInput(data=b"abc")
        assert doc.filename == "document"
        assert doc.mime_type == OCTET_STREAM_MIME_TYPE
        assert doc.file_type is None
        assert doc.title == ""
        assert doc.document_id == ""
        assert doc.metadata == {}
        assert doc.size == 3

    @pytest.mark.parametrize("data", ["a string", 123, None, [1, 2]])
    def test_non_bytes_data_raises_type_error(self, data):
        with pytest.raises(TypeError, match="must be bytes"):
            DocumentInput(data=data)  # type: ignore[arg-type]

    @pytest.mark.parametrize("data", [bytearray(b"ab"), memoryview(b"ab")])
    def test_bytes_like_accepted(self, data):
        doc = DocumentInput(data=data, filename="a.txt")
        assert doc.size == 2
        assert doc.text() == "ab"

    def test_frozen(self):
        doc = DocumentInput(data=b"x")
        with pytest.raises(dataclasses.FrozenInstanceError):
            doc.filename = "other"  # type: ignore[misc]

    def test_metadata_default_not_shared(self):
        a = DocumentInput(data=b"x")
        b = DocumentInput(data=b"y")
        a.metadata["k"] = 1
        assert b.metadata == {}

    def test_label_prefers_document_id(self):
        assert DocumentInput(data=b"x", filename="f.pdf", document_id="7").label == "7"
        assert DocumentInput(data=b"x", filename="f.pdf").label == "f.pdf"

    @pytest.mark.parametrize(
        ("filename", "document_id", "expected"),
        [
            ("contract.pdf", "", "contract"),
            ("dir/sub/contract.final.pdf", "", "contract.final"),
            ("", "12", "doc_12"),
            ("", "", "doc_upload"),
            ("   .pdf", "", "doc_upload"),
            ("  ", "5", "doc_5"),
        ],
    )
    def test_stem(self, filename, document_id, expected):
        doc = DocumentInput(data=b"x", filename=filename, document_id=document_id)
        assert doc.stem == expected

    def test_text_decodes_with_replacement(self):
        doc = DocumentInput(data=b"caf\xc3\xa9 \xff", filename="a.txt")
        assert doc.text() == "café �"
        assert DocumentInput(data="é".encode("latin-1")).text("latin-1") == "é"

    def test_from_path(self, tmp_path):
        path = tmp_path / "contract.pdf"
        path.write_bytes(b"%PDF-1.7")
        doc = DocumentInput.from_path(path, title="T", document_id="9")
        assert doc.data == b"%PDF-1.7"
        assert doc.filename == "contract.pdf"
        assert doc.mime_type == "application/pdf"
        assert doc.title == "T"
        assert doc.document_id == "9"

    def test_from_path_str_and_explicit_mime(self, tmp_path):
        path = tmp_path / "notes"
        path.write_bytes(b"hello")
        doc = DocumentInput.from_path(str(path), mime_type="text/plain")
        assert doc.mime_type == "text/plain"
        assert doc.file_type is FileTypeEnum.TXT

    def test_from_path_missing_file(self, tmp_path):
        with pytest.raises(FileNotFoundError):
            DocumentInput.from_path(tmp_path / "missing.pdf")

    def test_with_data(self):
        original = DocumentInput(
            data=b"docbytes",
            filename="a.doc",
            title="Title",
            document_id="3",
            metadata={"k": [1]},
        )
        converted = original.with_data(b"%PDF", filename="a.pdf", mime_type="application/pdf")
        assert converted.data == b"%PDF"
        assert converted.filename == "a.pdf"
        assert converted.mime_type == "application/pdf"
        assert converted.title == "Title"
        assert converted.document_id == "3"
        assert converted.metadata == {"k": [1]}
        # Original untouched; metadata dict is a copy.
        assert original.data == b"docbytes"
        converted.metadata["new"] = True
        assert "new" not in original.metadata

    def test_with_data_empty_mime_is_inferred(self):
        converted = DocumentInput(data=b"x", filename="a.doc").with_data(
            b"y", filename="a.pdf", mime_type=""
        )
        assert converted.mime_type == "application/pdf"


class TestFileTypeEnum:
    @pytest.mark.parametrize(
        ("mime", "expected"),
        [
            ("application/pdf", FileTypeEnum.PDF),
            ("text/plain", FileTypeEnum.TXT),
            ("text/markdown", FileTypeEnum.MD),
            (DOCX_MIME, FileTypeEnum.DOCX),
            ("application/txt", FileTypeEnum.TXT),  # legacy alias
            ("application/octet-stream", None),
            ("", None),
            ("APPLICATION/PDF", FileTypeEnum.PDF),  # case-insensitive
        ],
    )
    def test_from_mimetype(self, mime, expected):
        assert FileTypeEnum.from_mimetype(mime) is expected

    def test_legacy_alias_table(self):
        assert LEGACY_MIME_ALIASES["application/txt"] == "text/plain"

    @pytest.mark.parametrize("member", list(FileTypeEnum))
    def test_mimetype_round_trip(self, member):
        assert FileTypeEnum.from_mimetype(member.mimetype) is member
        assert FILE_TYPE_TO_MIME[member.value] == member.mimetype

    def test_every_member_mapped(self):
        assert {m.value for m in FileTypeEnum} == set(MIME_TO_FILE_TYPE.values())

    def test_labels(self):
        assert FileTypeEnum.PDF.label == "PDF"
        assert FileTypeEnum.TXT.label == "Plain Text"
        assert FileTypeEnum.MD.label == "Markdown"
        assert FileTypeEnum.DOCX.label == "Word Document"

    def test_str_enum(self):
        assert FileTypeEnum.PDF == "pdf"


def test_raw_content_type_is_normalized():
    doc = DocumentInput(data=b"x", filename="a", mime_type="TEXT/Plain; charset=utf-8")
    assert doc.mime_type == "text/plain"
    assert doc.file_type == FileTypeEnum.TXT
    assert FileTypeEnum.from_mimetype("Application/PDF; x=1") == FileTypeEnum.PDF
