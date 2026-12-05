"""Unit tests for the Docxodus REST parser (HTTP mocked)."""

import base64
import io
import json
import zipfile
from unittest.mock import patch

import pytest
from requests.exceptions import ConnectionError, HTTPError, Timeout

from doc_chipper.constants import BYTES_PER_MEGABYTE, DOCX_MIME_TYPE
from doc_chipper.core.document import DocumentInput
from doc_chipper.core.exceptions import DocumentParsingError
from doc_chipper.parsers.docxodus_parser import DocxodusServiceParser

_POST_PATH = "doc_chipper.parsers.docxodus_parser.requests.post"


def make_minimal_docx() -> bytes:
    """Create a minimal valid DOCX file (ZIP with required XML entries)."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'  # noqa: E501
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/word/document.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'  # noqa: E501
            "</Types>",
        )
        zf.writestr(
            "_rels/.rels",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '  # noqa: E501
            'Target="word/document.xml"/>'
            "</Relationships>",
        )
        zf.writestr(
            "word/document.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            "<w:body>"
            "<w:p><w:r><w:t>Hello World</w:t></w:r></w:p>"
            "</w:body>"
            "</w:document>",
        )
    return buf.getvalue()


class MockResponse:
    """Mock HTTP response for docxodus microservice."""

    def __init__(self, status_code, json_data):
        self.status_code = status_code
        self.json_data = json_data
        self.text = json.dumps(json_data)

    def json(self):
        return self.json_data

    def raise_for_status(self):
        if self.status_code >= 400:
            resp = type(
                "Response",
                (),
                {"status_code": self.status_code, "text": self.text},
            )()
            raise HTTPError(response=resp)


def _docx_document(data: bytes | None = None, title: str = "Test DOCX") -> DocumentInput:
    return DocumentInput(
        data=make_minimal_docx() if data is None else data,
        filename="test.docx",
        mime_type=DOCX_MIME_TYPE,
        title=title,
        document_id="3",
    )


def _sample_response():
    return {
        "title": "Test DOCX",
        "content": "Hello World",
        "pageCount": 1,
        "pawlsFileContent": [],
        "docLabels": [],
        "labelledText": [
            {
                "id": "ann-1",
                "annotationLabel": "PARAGRAPH",
                "rawText": "Hello World",
                "page": 0,
                "annotationJson": {"start": 0, "end": 11},
                "structural": True,
                "annotationType": "text",
                "parentId": None,
            }
        ],
        "relationships": [],
    }


@pytest.fixture
def parser():
    parser = DocxodusServiceParser(environ={})
    parser.service_url = "http://docxodus-parser:8080/parse"
    return parser


@pytest.fixture
def mock_post():
    with patch(_POST_PATH) as mocked:
        yield mocked


class TestDocxodusServiceParser:
    """Tests for the DocxodusServiceParser class."""

    def test_parse_document_success(self, parser, mock_post):
        """Test successful DOCX parsing via the microservice."""
        mock_post.return_value = MockResponse(200, _sample_response())
        parser.request_timeout = 30
        document = _docx_document()

        result = parser._parse_document_impl(document)

        assert result is not None
        assert result["content"] == "Hello World"
        assert result["page_count"] == 1
        assert len(result["labelled_text"]) == 1

        ann = result["labelled_text"][0]
        assert ann["annotationLabel"] == "PARAGRAPH"
        assert ann["rawText"] == "Hello World"

        # Verify request was made with base64-encoded DOCX
        mock_post.assert_called_once()
        call_kwargs = mock_post.call_args.kwargs
        payload = call_kwargs["json"]
        assert "docx_base64" in payload
        assert "filename" in payload
        assert base64.b64decode(payload["docx_base64"]) == document.data
        assert payload["filename"] == "Test DOCX"
        assert call_kwargs["timeout"] == 30

    def test_untitled_document_filename_falls_back_to_document_id(self, parser, mock_post):
        """Without a title, the upload filename is doc_<document_id>.docx."""
        mock_post.return_value = MockResponse(200, _sample_response())

        parser.parse_document(_docx_document(title=""))

        assert mock_post.call_args.kwargs["json"]["filename"] == "doc_3.docx"

    def test_parse_document_timeout(self, parser, mock_post):
        """Test that timeout raises transient DocumentParsingError."""
        mock_post.side_effect = Timeout("Connection timed out")
        parser.request_timeout = 5

        with pytest.raises(DocumentParsingError) as ctx:
            parser._parse_document_impl(_docx_document())

        assert ctx.value.is_transient

    def test_parse_document_connection_error(self, parser, mock_post):
        """Test that connection error raises transient DocumentParsingError."""
        mock_post.side_effect = ConnectionError("Connection refused")

        with pytest.raises(DocumentParsingError) as ctx:
            parser._parse_document_impl(_docx_document())

        assert ctx.value.is_transient

    def test_normalize_response_camel_to_snake(self):
        """Test camelCase to snake_case field normalization."""
        response = {
            "title": "Test",
            "content": "Hello",
            "pageCount": 3,
            "pawlsFileContent": [],
            "docLabels": ["CONTRACT"],
            "labelledText": [
                {
                    "annotationLabel": "HEADING",
                    "rawText": "Title",
                    "annotationJson": {"start": 0, "end": 5},
                    "parentId": "parent-1",
                    "annotationType": "text",
                    "contentModalities": ["text"],
                }
            ],
            "relationships": [
                {
                    "relationshipLabel": "CONTAINS",
                    "sourceAnnotationIds": ["a1"],
                    "targetAnnotationIds": ["a2"],
                }
            ],
            "structuralSetHash": "abc123",
            "fileType": "docx",
        }

        normalized = DocxodusServiceParser._normalize_response(response)

        # Top-level field normalization
        assert normalized["page_count"] == 3
        assert normalized["pawls_file_content"] == []
        assert normalized["doc_labels"] == ["CONTRACT"]
        assert normalized["structural_set_hash"] == "abc123"
        assert normalized["file_type"] == "docx"

        # Annotation field normalization
        # annotationLabel and rawText stay camelCase (OpenContractDocExport format)
        ann = normalized["labelled_text"][0]
        assert ann["annotationLabel"] == "HEADING"
        assert ann["rawText"] == "Title"
        assert ann["annotation_json"] == {"start": 0, "end": 5}
        assert ann["parent_id"] == "parent-1"
        # "text" is not in VALID_ANNOTATION_TYPES, so annotation_type is dropped
        assert "annotation_type" not in ann
        assert ann["content_modalities"] == ["text"]

        # Relationship field normalization
        rel = normalized["relationships"][0]
        assert rel["source_annotation_ids"] == ["a1"]
        assert rel["target_annotation_ids"] == ["a2"]

    def test_normalize_keeps_valid_annotation_type(self):
        """A valid annotationType survives normalization."""
        response = _sample_response()
        response["labelledText"][0]["annotationType"] = "SPAN_LABEL"

        normalized = DocxodusServiceParser._normalize_response(response)

        assert normalized["labelled_text"][0]["annotation_type"] == "SPAN_LABEL"

    def test_parse_document_http_4xx_error(self, parser, mock_post):
        """Test that a 4xx HTTP error raises a non-transient DocumentParsingError."""
        mock_post.return_value = MockResponse(400, {"error": "Bad request"})

        with pytest.raises(DocumentParsingError) as ctx:
            parser._parse_document_impl(_docx_document())

        assert not ctx.value.is_transient

    def test_parse_document_http_429_is_transient(self, parser, mock_post):
        """429 means the service is busy, so the error is retryable."""
        mock_post.return_value = MockResponse(429, {"error": "Too Many Requests"})

        with pytest.raises(DocumentParsingError) as ctx:
            parser._parse_document_impl(_docx_document())

        assert ctx.value.is_transient

    def test_parse_document_http_5xx_error(self, parser, mock_post):
        """Test that a 5xx HTTP error raises a transient DocumentParsingError."""
        mock_post.return_value = MockResponse(502, {"error": "Bad Gateway"})

        with pytest.raises(DocumentParsingError) as ctx:
            parser._parse_document_impl(_docx_document())

        assert ctx.value.is_transient

    def test_oversized_docx_raises_permanent(self, parser, mock_post):
        """A DOCX over max_file_size_mb fails permanently without an HTTP call."""
        parser.max_file_size_mb = 1

        with pytest.raises(DocumentParsingError) as ctx:
            parser._parse_document_impl(_docx_document(data=b"\0" * (2 * BYTES_PER_MEGABYTE)))

        assert not ctx.value.is_transient
        assert "DOCXODUS_MAX_FILE_SIZE_MB" in str(ctx.value)
        mock_post.assert_not_called()

    def test_no_file_returns_none(self, parser, mock_post):
        """Test that a document with no bytes returns None."""
        result = parser._parse_document_impl(_docx_document(data=b"", title="Empty Doc"))

        assert result is None
        mock_post.assert_not_called()

    def test_no_file_via_public_api_is_transient_error(self, parser, mock_post):
        """parse_document turns the impl's None into a DocumentParsingError."""
        with pytest.raises(DocumentParsingError) as ctx:
            parser.parse_document(_docx_document(data=b""))

        assert ctx.value.is_transient
