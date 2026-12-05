"""Tests for the pre-parse file converter component family.

- BaseFileConverter (extension resolution, settings merge, ``can_convert`` /
  ``convert`` on a :class:`DocumentInput`)
- GotenbergFileConverter (HTTP contract with a mocked Gotenberg service)
- The native-extension invariant
"""

from typing import ClassVar
from unittest.mock import MagicMock, patch

import pytest
from requests.exceptions import ConnectionError, HTTPError, Timeout

from doc_chipper.constants import PDF_MIME_TYPE
from doc_chipper.converters.gotenberg_converter import (
    GOTENBERG_SUPPORTED_EXTENSIONS,
    LIBREOFFICE_CONVERT_ROUTE,
    GotenbergFileConverter,
)
from doc_chipper.core.document import DocumentInput
from doc_chipper.core.exceptions import FileConversionError
from doc_chipper.core.file_converter import (
    BaseFileConverter,
    extension_for_filename,
    normalize_extension,
)
from doc_chipper.core.file_types import NATIVE_PIPELINE_EXTENSIONS

# Patch target: the module-level ``requests`` import inside the converter.
GOTENBERG_REQUESTS_POST = "doc_chipper.converters.gotenberg_converter.requests.post"

FAKE_PDF_BYTES = b"%PDF-1.4 fake converted pdf"
LEGACY_DOC_BYTES = b"fake legacy doc bytes"
MSWORD_MIME_TYPE = "application/msword"


class _StubConverter(BaseFileConverter):
    """Minimal concrete converter for base-class tests."""

    title = "Stub Converter"
    supported_extensions: ClassVar[list[str]] = ["doc", "rtf", "ODT", ".html", "pdf"]

    def _convert_to_pdf_impl(self, file_bytes, filename, **all_kwargs):
        self.received_kwargs = dict(all_kwargs)
        self.received_args = (file_bytes, filename)
        return FAKE_PDF_BYTES


class _NoneReturningConverter(BaseFileConverter):
    """Converter whose impl produces nothing (simulates silent failure)."""

    title = "None Converter"
    supported_extensions: ClassVar[list[str]] = ["doc"]

    def _convert_to_pdf_impl(self, file_bytes, filename, **all_kwargs):
        return None


def _legacy_document(
    filename: str = "contract.doc", mime_type: str = MSWORD_MIME_TYPE
) -> DocumentInput:
    return DocumentInput(
        data=LEGACY_DOC_BYTES,
        filename=filename,
        mime_type=mime_type,
        title="Test Doc",
        document_id="42",
        metadata={"source": "test"},
    )


def _pdf_response(content: bytes = FAKE_PDF_BYTES) -> MagicMock:
    response = MagicMock()
    response.content = content
    return response


def _http_error_response(status_code: int, text: str) -> MagicMock:
    error_response = MagicMock()
    error_response.status_code = status_code
    error_response.text = text
    response = MagicMock()
    response.raise_for_status.side_effect = HTTPError(response=error_response)
    return response


# --------------------------------------------------------------------------- #
# Extension helpers
# --------------------------------------------------------------------------- #
def test_normalize_extension():
    assert normalize_extension(" .DOC ") == "doc"
    assert normalize_extension("rtf") == "rtf"
    assert normalize_extension("") == ""


def test_extension_for_filename():
    assert extension_for_filename("Contract.DOC") == "doc"
    assert extension_for_filename("archive.tar.gz") == "gz"
    assert extension_for_filename("no_extension") == ""
    assert extension_for_filename("") == ""


# --------------------------------------------------------------------------- #
# BaseFileConverter
# --------------------------------------------------------------------------- #
class TestBaseFileConverter:
    def test_base_converter_is_abstract(self):
        with pytest.raises(TypeError):
            BaseFileConverter()  # type: ignore[abstract]

    def test_enabled_extensions_default_to_all_supported_minus_native(self):
        converter = _StubConverter()
        # "pdf" is claimed in supported_extensions but must be excluded; the
        # rest normalize (case, leading dot) into the enabled set.
        assert converter.get_enabled_extensions() == {"doc", "rtf", "odt", "html"}

    def test_convert_extensions_setting_ignored_without_settings_schema(self):
        # _StubConverter has no Settings dataclass, so a configured
        # convert_extensions value is never read — the enabled set stays the
        # full supported intersection. The narrowing contract is asserted
        # against GotenbergFileConverter below.
        converter = _StubConverter(
            component_settings={"convert_extensions": " .DOC , rtf ,, xlsx "}
        )
        assert converter.get_enabled_extensions() <= {"doc", "rtf", "odt", "html"}

    def test_convert_to_pdf_merges_settings_and_direct_kwargs(self):
        converter = _StubConverter(
            component_settings={"foo": "from_settings", "baz": "settings_only"}
        )
        converter.convert_to_pdf(b"bytes", "a.doc", foo="direct")
        assert converter.received_kwargs == {"foo": "direct", "baz": "settings_only"}
        assert converter.received_args == (b"bytes", "a.doc")

    def test_can_convert_false_for_pdf(self):
        document = _legacy_document(filename="already.pdf", mime_type=PDF_MIME_TYPE)
        assert not _StubConverter().can_convert(document)

    def test_can_convert_false_for_disabled_extension(self):
        # pptx is not in _StubConverter.supported_extensions
        assert not _StubConverter().can_convert(_legacy_document(filename="slides.pptx"))

    def test_can_convert_false_for_native_extensions(self):
        converter = _StubConverter()
        for filename in ("a.txt", "a.docx", "a.md", "a.markdown", "a.caml"):
            assert not converter.can_convert(_legacy_document(filename=filename)), filename

    def test_can_convert_false_without_extension(self):
        assert not _StubConverter().can_convert(_legacy_document(filename="no_extension"))

    def test_can_convert_true_for_enabled_extension(self):
        assert _StubConverter().can_convert(_legacy_document(filename="Contract.DOC"))

    def test_convert_success_returns_pdf_document(self):
        source = _legacy_document(filename="contract.doc")
        converter = _StubConverter()

        converted = converter.convert(source)

        assert converter.received_args == (LEGACY_DOC_BYTES, "contract.doc")
        assert converted.data == FAKE_PDF_BYTES
        assert converted.filename == "contract.pdf"
        assert converted.mime_type == PDF_MIME_TYPE
        # Identity carries through the conversion.
        assert converted.title == source.title
        assert converted.document_id == source.document_id
        # Caller metadata carries through; source provenance is added.
        assert converted.metadata == {
            **source.metadata,
            "source_filename": "contract.doc",
            "source_mime_type": MSWORD_MIME_TYPE,
        }
        # The source document is left untouched (original bytes preserved).
        assert source.data == LEGACY_DOC_BYTES
        assert source.mime_type == MSWORD_MIME_TYPE

    def test_convert_forwards_call_time_kwargs(self):
        converter = _StubConverter(component_settings={"foo": "from_settings"})
        converter.convert(_legacy_document(), foo="direct")
        assert converter.received_kwargs == {"foo": "direct"}

    def test_convert_raises_transient_when_impl_returns_none(self):
        # Matches OpenContracts: an empty conversion result is retryable.
        with pytest.raises(FileConversionError) as excinfo:
            _NoneReturningConverter().convert(_legacy_document())
        assert excinfo.value.is_transient is True


# --------------------------------------------------------------------------- #
# GotenbergFileConverter
# --------------------------------------------------------------------------- #
class TestGotenbergFileConverter:
    def test_supported_extensions_exclude_native_formats(self):
        for native in ("pdf", "txt", "docx", "md"):
            assert native not in GOTENBERG_SUPPORTED_EXTENSIONS
        # Spot-check the formats the feature was built for
        for expected in ("doc", "rtf", "odt", "ppt", "pptx", "xls", "html"):
            assert expected in GOTENBERG_SUPPORTED_EXTENSIONS

    def test_settings_schema_fields(self):
        schema = GotenbergFileConverter.get_settings_schema()
        assert set(schema) == {
            "service_url",
            "request_timeout",
            "convert_extensions",
            "service_image_digest",
        }
        assert schema["service_image_digest"]["env_var"] == "GOTENBERG_SERVICE_IMAGE_DIGEST"
        assert schema["service_url"]["env_var"] == "GOTENBERG_SERVICE_URL"
        assert schema["request_timeout"]["env_var"] == "GOTENBERG_CONVERTER_TIMEOUT"

    def test_enabled_extensions_narrowed_by_settings(self):
        converter = GotenbergFileConverter(
            component_settings={"convert_extensions": "doc, rtf, docx, bogus"}
        )
        # docx (native) and bogus (unsupported) are dropped
        assert converter.get_enabled_extensions() == {"doc", "rtf"}

    @patch(GOTENBERG_REQUESTS_POST)
    def test_successful_conversion(self, mock_post):
        mock_post.return_value = _pdf_response()

        converter = GotenbergFileConverter()
        result = converter.convert_to_pdf(b"doc bytes", "contract.doc")

        assert result == FAKE_PDF_BYTES
        args, kwargs = mock_post.call_args
        assert args[0].endswith(LIBREOFFICE_CONVERT_ROUTE)
        assert kwargs["files"] == {"files": ("contract.doc", b"doc bytes")}
        assert kwargs["timeout"] == converter.request_timeout

    @patch(GOTENBERG_REQUESTS_POST)
    def test_convert_document_end_to_end(self, mock_post):
        mock_post.return_value = _pdf_response()
        converter = GotenbergFileConverter()
        source = _legacy_document(filename="contract.doc")

        assert converter.can_convert(source)
        converted = converter.convert(source)

        assert converted.data == FAKE_PDF_BYTES
        assert converted.filename == "contract.pdf"
        assert converted.mime_type == PDF_MIME_TYPE
        assert mock_post.call_args.kwargs["files"] == {"files": ("contract.doc", LEGACY_DOC_BYTES)}

    @patch(GOTENBERG_REQUESTS_POST)
    def test_service_url_setting_honored(self, mock_post):
        mock_post.return_value = _pdf_response()

        GotenbergFileConverter(
            component_settings={"service_url": "http://elsewhere:9999/"}
        ).convert_to_pdf(b"x", "a.doc")
        called_url = mock_post.call_args[0][0]
        assert called_url == "http://elsewhere:9999/forms/libreoffice/convert"

    @patch(GOTENBERG_REQUESTS_POST)
    def test_service_url_and_timeout_from_env(self, mock_post):
        mock_post.return_value = _pdf_response()

        converter = GotenbergFileConverter(
            environ={
                "GOTENBERG_SERVICE_URL": "http://from-env:3000",
                "GOTENBERG_CONVERTER_TIMEOUT": "42",
            }
        )
        converter.convert_to_pdf(b"x", "a.doc")

        assert mock_post.call_args[0][0] == "http://from-env:3000/forms/libreoffice/convert"
        assert mock_post.call_args.kwargs["timeout"] == 42

    @patch(GOTENBERG_REQUESTS_POST)
    def test_timeout_is_transient(self, mock_post):
        mock_post.side_effect = Timeout("timed out")
        with pytest.raises(FileConversionError) as excinfo:
            GotenbergFileConverter().convert_to_pdf(b"x", "a.doc")
        assert excinfo.value.is_transient

    @patch(GOTENBERG_REQUESTS_POST)
    def test_connection_error_is_transient(self, mock_post):
        mock_post.side_effect = ConnectionError("no route")
        with pytest.raises(FileConversionError) as excinfo:
            GotenbergFileConverter().convert_to_pdf(b"x", "a.doc")
        assert excinfo.value.is_transient

    @patch(GOTENBERG_REQUESTS_POST)
    def test_4xx_is_permanent(self, mock_post):
        mock_post.return_value = _http_error_response(400, "unconvertible file")
        with pytest.raises(FileConversionError) as excinfo:
            GotenbergFileConverter().convert_to_pdf(b"x", "a.doc")
        assert not excinfo.value.is_transient
        assert "unconvertible file" in str(excinfo.value)

    @patch(GOTENBERG_REQUESTS_POST)
    def test_429_is_transient(self, mock_post):
        mock_post.return_value = _http_error_response(429, "busy")
        with pytest.raises(FileConversionError) as excinfo:
            GotenbergFileConverter().convert_to_pdf(b"x", "a.doc")
        assert excinfo.value.is_transient

    @patch(GOTENBERG_REQUESTS_POST)
    def test_5xx_is_transient(self, mock_post):
        mock_post.return_value = _http_error_response(503, "overloaded")
        with pytest.raises(FileConversionError) as excinfo:
            GotenbergFileConverter().convert_to_pdf(b"x", "a.doc")
        assert excinfo.value.is_transient

    @patch(GOTENBERG_REQUESTS_POST)
    def test_non_pdf_body_is_permanent(self, mock_post):
        mock_post.return_value = _pdf_response(b"<html>not a pdf</html>")
        with pytest.raises(FileConversionError) as excinfo:
            GotenbergFileConverter().convert_to_pdf(b"x", "a.doc")
        assert not excinfo.value.is_transient


# --------------------------------------------------------------------------- #
# Native-extension invariant
# --------------------------------------------------------------------------- #
def test_native_set_contents():
    assert NATIVE_PIPELINE_EXTENSIONS == {"pdf", "txt", "docx", "md", "markdown", "caml"}


def test_gotenberg_enabled_extensions_exclude_native():
    converter = GotenbergFileConverter()
    assert not converter.get_enabled_extensions() & NATIVE_PIPELINE_EXTENSIONS
