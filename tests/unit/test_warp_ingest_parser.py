"""Unit tests for the Warp-Ingest REST parser.

Mirrors the DoclingParser REST tests: the HTTP call is mocked so the tests
exercise request construction, response extraction and error classification
without a running Warp-Ingest microservice.
"""

import json
from unittest.mock import MagicMock, patch

import pytest
from requests.exceptions import ConnectionError, RequestException, Timeout

from doc_chipper.constants import BYTES_PER_MEGABYTE, WARP_INGEST_PARSER_REQUEST_TIMEOUT_SECONDS
from doc_chipper.core.exceptions import DocumentParsingError
from doc_chipper.parsers.warp_ingest_parser import (
    WARP_INGEST_API_KEY_HEADER,
    WarpIngestParser,
)
from tests.helpers import pdf_document

_POST_PATH = "doc_chipper.parsers.warp_ingest_parser.requests.post"
_AUTH_PATH = "doc_chipper.parsers.warp_ingest_parser.maybe_add_cloud_run_auth"

_PDF_CONTENT = b"%PDF-1.7\n1 0 obj\n<</Type/Catalog>>\nendobj\n%%EOF\n"


class MockResponse:
    """Minimal stand-in for requests.Response."""

    def __init__(self, status_code, json_data):
        self.status_code = status_code
        self.json_data = json_data
        self.text = json.dumps(json_data)

    def json(self):
        return self.json_data

    def raise_for_status(self):
        if self.status_code >= 400:
            raise Exception(f"HTTP Error: {self.status_code}")


def _sample_export():
    """A realistic OpenContractDocExport as returned under response['result']."""
    return {
        "title": "Test Document",
        "content": "Sample document content",
        "description": "Test Description",
        "pawls_file_content": [
            {
                "page": {"width": 612, "height": 792, "index": 0},
                "tokens": [{"x": 100, "y": 100, "width": 50, "height": 20, "text": "Sample"}],
            }
        ],
        "page_count": 1,
        "doc_labels": [],
        "labelled_text": [
            {
                "id": "text-1",
                "annotationLabel": "Paragraph",
                "rawText": "Sample document content",
                "page": 0,
                "annotation_json": {
                    "0": {
                        "bounds": {
                            "left": 100,
                            "top": 100,
                            "right": 150,
                            "bottom": 120,
                        },
                        "tokensJsons": [{"pageIndex": 0, "tokenIndex": 0}],
                        "rawText": "Sample document content",
                    }
                },
                "parent_id": None,
                "annotation_type": "TOKEN_LABEL",
                "structural": True,
            }
        ],
        "relationships": [],
        "file_type": "application/pdf",
    }


def _sample_response():
    """The full Warp-Ingest envelope wrapping the export under 'result'."""
    return {"page_dim": [[612, 792]], "num_pages": 1, "result": _sample_export()}


def _document(data: bytes = _PDF_CONTENT, title: str = "Test Document"):
    return pdf_document(data, title=title, document_id="7")


@pytest.fixture
def parser():
    return WarpIngestParser(environ={})


@pytest.fixture
def mock_post():
    with patch(_POST_PATH) as mocked:
        yield mocked


class TestWarpIngestParser:
    """Tests for the WarpIngestParser class."""

    def test_parse_document_success(self, parser, mock_post):
        """A successful parse returns the export from response['result']."""
        mock_post.return_value = MockResponse(200, _sample_response())

        result = parser.parse_document(_document())

        assert result is not None
        # The 'result' payload is unwrapped and returned verbatim.
        assert result["title"] == "Test Document"
        assert result["content"] == "Sample document content"
        assert result["page_count"] == 1
        assert len(result["labelled_text"]) == 1
        assert result["labelled_text"][0]["annotationLabel"] == "Paragraph"

    def test_request_is_built_correctly(self, parser, mock_post):
        """The multipart request carries the right params, file field and headers."""
        mock_post.return_value = MockResponse(200, _sample_response())
        parser.api_key = "test-key"

        parser.parse_document(_document())

        mock_post.assert_called_once()
        kwargs = mock_post.call_args.kwargs

        # Query params: opencontracts render format + lowercase bool strings.
        params = kwargs["params"]
        assert params["render_format"] == "opencontracts"
        assert params["apply_ocr"] == "false"
        assert params["disable_ocr"] == "false"
        assert params["semantic_units"] == "false"
        assert params["include_images"] == "false"

        # Multipart file field named "file" with an explicit PDF content type,
        # carrying the document's bytes unchanged.
        files = kwargs["files"]
        assert "file" in files
        filename, payload, content_type = files["file"]
        assert filename.lower().endswith(".pdf")
        assert payload == _PDF_CONTENT
        assert content_type == "application/pdf"

        # API key rides on X-API-Key (not Authorization), leaving Authorization
        # free for a Cloud Run IAM id_token.
        assert kwargs["headers"][WARP_INGEST_API_KEY_HEADER] == "test-key"

        # The configured request timeout is forwarded to requests.post.
        assert kwargs["timeout"] == parser.request_timeout

    def test_no_api_key_header_when_unset(self, parser, mock_post):
        """No X-API-Key header is sent when the api_key setting is blank."""
        mock_post.return_value = MockResponse(200, _sample_response())
        parser.api_key = ""

        parser.parse_document(_document())

        headers = mock_post.call_args.kwargs["headers"]
        assert WARP_INGEST_API_KEY_HEADER not in headers

    def test_call_time_override_flags(self, parser, mock_post):
        """apply_ocr / semantic_units passed at call time override the settings."""
        mock_post.return_value = MockResponse(200, _sample_response())

        parser.parse_document(_document(), apply_ocr=True, semantic_units=True)

        params = mock_post.call_args.kwargs["params"]
        assert params["apply_ocr"] == "true"
        assert params["semantic_units"] == "true"

    def test_disable_ocr_and_include_images_overrides(self, parser, mock_post):
        """disable_ocr / include_images passed at call time reach the query params."""
        mock_post.return_value = MockResponse(200, _sample_response())

        parser.parse_document(_document(), disable_ocr=True, include_images=True)

        params = mock_post.call_args.kwargs["params"]
        assert params["disable_ocr"] == "true"
        assert params["include_images"] == "true"

    def test_cloud_run_iam_auth_header_path(self, parser, mock_post):
        """use_cloud_run_iam_auth forwards force=True and its Authorization header."""
        mock_post.return_value = MockResponse(200, _sample_response())
        parser.use_cloud_run_iam_auth = True
        parser.api_key = "k"

        with patch(_AUTH_PATH) as mock_auth:
            mock_auth.side_effect = lambda url, headers, force: {
                **headers,
                "Authorization": "Bearer id-token",
            }
            parser.parse_document(_document())

        # maybe_add_cloud_run_auth called with the service URL and force flag.
        assert mock_auth.call_args.kwargs.get("force") is True
        sent_headers = mock_post.call_args.kwargs["headers"]
        assert sent_headers["Authorization"] == "Bearer id-token"
        # API key still rides on its own header alongside the IAM bearer.
        assert sent_headers[WARP_INGEST_API_KEY_HEADER] == "k"

    def test_secret_api_key_redacted_in_logs(self, parser, mock_post, caplog):
        """The api_key secret must not appear in the base parser's INFO log line."""
        mock_post.return_value = MockResponse(200, _sample_response())

        # Simulate resolved component settings carrying the secret.
        with (
            patch.object(
                parser,
                "get_component_settings",
                return_value={"api_key": "super-secret-key-xyz", "apply_ocr": False},
            ),
            caplog.at_level("INFO", logger="doc_chipper.core.parser"),
        ):
            parser.parse_document(_document())

        joined = "\n".join(
            r.getMessage() for r in caplog.records if r.name == "doc_chipper.core.parser"
        )
        assert "super-secret-key-xyz" not in joined
        assert "***" in joined

    def test_api_key_resolves_from_env(self, mock_post):
        """The api_key setting is read from WARP_INGEST_API_KEY."""
        mock_post.return_value = MockResponse(200, _sample_response())
        parser = WarpIngestParser(environ={"WARP_INGEST_API_KEY": "env-key"})

        parser.parse_document(_document())

        assert mock_post.call_args.kwargs["headers"][WARP_INGEST_API_KEY_HEADER] == "env-key"

    def test_mutually_exclusive_ocr_flags(self, parser, mock_post):
        """apply_ocr + disable_ocr both true fails fast without an HTTP call."""
        with pytest.raises(DocumentParsingError) as ctx:
            parser.parse_document(_document(), apply_ocr=True, disable_ocr=True)

        assert not ctx.value.is_transient
        mock_post.assert_not_called()

    def test_empty_pdf_raises_permanent(self, parser, mock_post):
        """A document with no bytes fails permanently (no retry)."""
        with pytest.raises(DocumentParsingError) as ctx:
            parser.parse_document(_document(data=b"", title="No File"))

        assert not ctx.value.is_transient
        mock_post.assert_not_called()

    def test_oversized_pdf_raises_permanent(self, parser, mock_post):
        """A PDF over max_file_size_mb fails fast without an HTTP call."""
        parser.max_file_size_mb = 1  # cap below the 2 MB payload

        with pytest.raises(DocumentParsingError) as ctx:
            parser.parse_document(_document(data=b"\0" * (2 * BYTES_PER_MEGABYTE)))

        assert not ctx.value.is_transient
        assert "MB" in str(ctx.value)
        mock_post.assert_not_called()

    def test_malicious_title_sanitized_in_multipart_filename(self, parser, mock_post):
        """CR/LF in the document title cannot leak into the multipart filename."""
        mock_post.return_value = MockResponse(200, _sample_response())

        parser.parse_document(_document(title="evil\r\nContent-Disposition: x"))

        filename = mock_post.call_args.kwargs["files"]["file"][0]
        assert "\r" not in filename
        assert "\n" not in filename
        assert filename.lower().endswith(".pdf")

    def test_untitled_document_falls_back_to_document_id(self, parser, mock_post):
        """Without a title, the multipart filename is doc_<document_id>.pdf."""
        mock_post.return_value = MockResponse(200, _sample_response())

        parser.parse_document(_document(title=""))

        assert mock_post.call_args.kwargs["files"]["file"][0] == "doc_7.pdf"

    def test_timeout_is_transient(self, parser, mock_post):
        mock_post.side_effect = Timeout()

        with pytest.raises(DocumentParsingError) as ctx:
            parser.parse_document(_document())

        assert ctx.value.is_transient
        assert "timed out" in str(ctx.value)

    def test_connection_error_is_transient(self, parser, mock_post):
        mock_post.side_effect = ConnectionError()

        with pytest.raises(DocumentParsingError) as ctx:
            parser.parse_document(_document())

        assert ctx.value.is_transient
        assert "Failed to connect" in str(ctx.value)

    def test_4xx_is_not_transient(self, parser, mock_post):
        """4xx (e.g. 415 unsupported media type, 401 auth) is permanent."""
        mock_response = MagicMock()
        mock_response.status_code = 415
        mock_response.text = "Unsupported Media Type"
        error = RequestException("Unsupported Media Type")
        error.response = mock_response
        mock_post.side_effect = error

        with pytest.raises(DocumentParsingError) as ctx:
            parser.parse_document(_document())

        assert not ctx.value.is_transient

    def test_429_is_transient(self, parser, mock_post):
        """429 means the service is busy, so the error is retryable."""
        mock_response = MagicMock()
        mock_response.status_code = 429
        mock_response.text = "Too Many Requests"
        error = RequestException("Too Many Requests")
        error.response = mock_response
        mock_post.side_effect = error

        with pytest.raises(DocumentParsingError) as ctx:
            parser.parse_document(_document())

        assert ctx.value.is_transient

    def test_5xx_is_transient(self, parser, mock_post):
        mock_response = MagicMock()
        mock_response.status_code = 503
        mock_response.text = "Service Unavailable"
        error = RequestException("Service Unavailable")
        error.response = mock_response
        mock_post.side_effect = error

        with pytest.raises(DocumentParsingError) as ctx:
            parser.parse_document(_document())

        assert ctx.value.is_transient

    def test_malformed_json_body_is_transient(self, parser, mock_post):
        """A 200 with a truncated/non-JSON body is a classified transient error."""
        bad_response = MagicMock()
        bad_response.status_code = 200
        bad_response.raise_for_status = MagicMock()
        bad_response.json.side_effect = ValueError("Expecting value")
        mock_post.return_value = bad_response

        with pytest.raises(DocumentParsingError) as ctx:
            parser.parse_document(_document())

        assert ctx.value.is_transient
        assert "non-JSON" in str(ctx.value)


class TestWarpIngestExtractExport:
    """Unit tests for the static response-extraction helper."""

    def test_reads_result_key(self):
        export = WarpIngestParser._extract_export(_sample_response(), label="1")
        assert export["content"] == "Sample document content"

    def test_falls_back_to_top_level_export(self):
        """If a future API returns the export unwrapped, it is still accepted."""
        export = WarpIngestParser._extract_export(_sample_export(), label="1")
        assert export["content"] == "Sample document content"

    def test_missing_payload_raises_permanent(self):
        with pytest.raises(DocumentParsingError) as ctx:
            WarpIngestParser._extract_export({"page_dim": [], "num_pages": 0}, label="1")
        assert not ctx.value.is_transient

    def test_non_dict_response_raises_permanent(self):
        with pytest.raises(DocumentParsingError) as ctx:
            WarpIngestParser._extract_export(["not", "a", "dict"], label="1")
        assert not ctx.value.is_transient


class TestWarpIngestSafeFilename:
    """Unit tests for the multipart-filename sanitizer."""

    def test_plain_title_gets_pdf_suffix(self):
        assert WarpIngestParser._safe_pdf_filename("My Contract", "7") == "My Contract.pdf"

    def test_existing_pdf_suffix_preserved(self):
        assert WarpIngestParser._safe_pdf_filename("report.pdf", "7") == "report.pdf"

    def test_control_chars_and_separators_stripped(self):
        out = WarpIngestParser._safe_pdf_filename('a\r\nb/c\\d"e', "7")
        for bad in ("\r", "\n", "/", "\\", '"'):
            assert bad not in out
        assert out.endswith(".pdf")

    def test_empty_or_none_title_falls_back_to_id(self):
        assert WarpIngestParser._safe_pdf_filename(None, "42") == "doc_42.pdf"
        assert WarpIngestParser._safe_pdf_filename("   ", "42") == "doc_42.pdf"


class TestWarpIngestParserSettings:
    """The dataclass defaults must agree with the shared constants."""

    def test_settings_request_timeout_matches_constant(self):
        assert (
            WarpIngestParser.Settings().request_timeout
            == WARP_INGEST_PARSER_REQUEST_TIMEOUT_SECONDS
        )

    def test_default_service_url_targets_parse_endpoint(self):
        assert WarpIngestParser.Settings().service_url.endswith("/api/parse")

    def test_default_max_file_size_is_positive(self):
        assert WarpIngestParser.Settings().max_file_size_mb > 0
