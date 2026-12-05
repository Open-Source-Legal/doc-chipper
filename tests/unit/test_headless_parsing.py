"""Headless parsing: document bytes in, export out, no database or storage.

Ported from OpenContracts' ``test_remote_ingest_parsers.py``. OpenContracts
had two parse paths — the server path that loaded a ``Document`` row and read
Django storage, and the remote-ingest worker path that parsed raw bytes — and
those tests pinned the two to produce identical exports. Doc Chipper only has the
bytes path, so the ports assert the equivalent invariants: the public entry
points (``run_pipeline``, ``parse_document``, ``parse_pdf_bytes``) agree with
each other, route on MIME type rather than filename, and emit exports whose
offsets, IDs and links are self-consistent.

The remote-ingest CLI/worker machinery those tests also covered (checkpoint
identities, ledger, multipart upload, metadata envelopes, config-file
redaction, ``normalize_and_validate_export``) has no Doc Chipper counterpart and
is not ported.
"""

from copy import deepcopy
from unittest.mock import Mock, patch

import pytest

from doc_chipper.core.document import DocumentInput
from doc_chipper.parsers.docling_parser_rest import DoclingParser
from doc_chipper.parsers.docxodus_parser import DocxodusServiceParser
from doc_chipper.parsers.oc_text_parser import TxtParser
from doc_chipper.parsers.warp_ingest_parser import WarpIngestParser
from doc_chipper.pipeline import PipelineOptions, run_pipeline
from tests.helpers import make_test_pdf
from tests.unit.test_docxodus_parser import make_minimal_docx
from tests.unit.test_warp_ingest_parser import _sample_export

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
EXPORT_KEYS = ("content", "pawls_file_content", "page_count", "labelled_text", "relationships")


def span_export():
    """A DOCX-style span export with a parent/child link and a relationship."""
    return {
        "content": "Heading\nBody paragraph.",
        "page_count": 1,
        "pawls_file_content": [],
        "file_type": DOCX_MIME,
        "labelled_text": [
            {
                "id": "heading",
                "annotationLabel": "Heading",
                "rawText": "Heading",
                "annotation_json": {"start": 0, "end": 7},
                "structural": True,
            },
            {
                "id": "body",
                "parent_id": "heading",
                "annotationLabel": "Paragraph",
                "rawText": "Body paragraph.",
                "annotation_json": {"start": 8, "end": 23},
                "structural": True,
            },
        ],
        "relationships": [
            {
                "relationshipLabel": "contains",
                "source_annotation_ids": ["heading"],
                "target_annotation_ids": ["body"],
            }
        ],
    }


def _fresh_json_response(body):
    """A ``requests.post`` return value whose ``.json()`` is a fresh copy.

    Parsers normalize (and may mutate) the decoded body, so every call must
    see its own copy or two parse paths would share state and trivially agree.
    """
    return Mock(json=lambda: deepcopy(body), raise_for_status=lambda: None)


class TestTxtHeadless:
    """Port of ``test_txt_server_and_remote_share_offsets_and_ids``."""

    TEXT = "Heading\n\nBody paragraph with café.\n\nFinal paragraph."
    CHUNKERS = [
        {"name": "paragraph"},
        {"name": "sliding_window", "window_size": 35, "overlap": 5},
    ]

    def _document(self):
        # The legacy MIME alias plus a misleading extension: routing must
        # follow the MIME type, never the filename.
        return DocumentInput(
            data=self.TEXT.encode("utf-8"),
            filename="misleading.pdf",
            mime_type="application/txt",
            title="source.txt",
        )

    def test_pipeline_and_parser_share_offsets_and_ids(self):
        document = self._document()
        result = run_pipeline(
            document, PipelineOptions(settings={"text": {"chunkers": self.CHUNKERS}})
        )
        direct = TxtParser(environ={}).parse_document(document, chunkers=self.CHUNKERS)

        assert result.parser == "text"
        remote = result.export
        for key in ("content", "pawls_file_content", "page_count", "labelled_text"):
            assert remote[key] == direct[key]

        labelled = remote["labelled_text"]
        assert labelled
        assert len({ann["id"] for ann in labelled}) == len(labelled)
        for ann in labelled:
            span = ann["annotation_json"]
            # Character (not byte) offsets, across the non-ASCII "é".
            assert self.TEXT[span["start"] : span["end"]] == ann["rawText"]
            assert ann["annotation_type"] == "SPAN_LABEL"


class TestDocxHeadless:
    """Port of ``test_docx_server_and_remote_share_normalization_and_links``."""

    def _camel_payload(self):
        payload = span_export()
        payload["labelledText"] = payload.pop("labelled_text")
        for ann in payload["labelledText"]:
            ann["annotationJson"] = ann.pop("annotation_json")
            ann["annotationType"] = "UnrecognizedDocxodusType"
            if "parent_id" in ann:
                ann["parentId"] = ann.pop("parent_id")
        return payload

    def test_normalization_preserves_links_through_public_api(self):
        source = make_minimal_docx()
        document = DocumentInput(
            data=source, filename="source.docx", mime_type=DOCX_MIME, title="source.docx"
        )
        parser = DocxodusServiceParser(environ={})
        with patch(
            "doc_chipper.parsers.docxodus_parser.requests.post",
            return_value=_fresh_json_response(self._camel_payload()),
        ) as post:
            via_document = parser.parse_document(document)
            via_bytes = parser.parse_docx_bytes(source, document=document)

        # The service's upload filename is the caller-supplied title.
        assert post.call_args.kwargs["json"]["filename"] == document.title
        for key in EXPORT_KEYS:
            assert via_document[key] == via_bytes[key]

        expected = span_export()
        assert via_document["content"] == expected["content"]
        assert via_document["relationships"] == expected["relationships"]
        heading, body = via_document["labelled_text"]
        # An unrecognized annotationType is dropped so the importer falls back
        # to the file-type default label type (SPAN_LABEL for DOCX).
        assert "annotation_type" not in heading
        assert "annotation_type" not in body
        assert body["parent_id"] == heading["id"] == "heading"
        assert body["annotation_json"] == {"start": 8, "end": 23}

    def test_container_span_text_is_exact_without_changing_heading_text(self):
        """Port of ``test_docx_container_span_text_is_exact_without_changing_heading_text``.

        A container annotation keeps the service's (empty) heading ``rawText``
        while its span's ``text`` field carries the exact covered content.
        """
        export = span_export()
        export["labelled_text"][0]["rawText"] = ""
        export["labelled_text"][0]["annotation_json"] = {
            "start": 0,
            "end": len(export["content"]),
            "text": "",
        }
        normalized = DocxodusServiceParser._normalize_response(export)
        parent = normalized["labelled_text"][0]
        assert parent["rawText"] == ""
        assert parent["annotation_json"]["text"] == export["content"]
        assert normalized["labelled_text"][1]["parent_id"] == parent["id"]


class TestPdfHeadless:
    """Port of ``test_pdf_server_bytes_and_remote_parity``.

    ``parse_document(DocumentInput)`` and ``parse_pdf_bytes(bytes)`` are the
    two public entry points; they must return the same export.
    """

    @pytest.mark.parametrize(
        ("parser_cls", "module", "settings", "wrap_result"),
        [
            (
                DoclingParser,
                "doc_chipper.parsers.docling_parser_rest",
                {"service_url": "http://parser/parse", "extract_images": False},
                False,
            ),
            (
                WarpIngestParser,
                "doc_chipper.parsers.warp_ingest_parser",
                {"service_url": "http://parser/parse", "api_key": "private-key"},
                True,
            ),
        ],
        ids=["docling", "warp_ingest"],
    )
    def test_document_and_bytes_entry_points_agree(self, parser_cls, module, settings, wrap_result):
        source = make_test_pdf(1)
        document = DocumentInput(
            data=source, filename="misleading.txt", mime_type="application/pdf", title="source"
        )
        payload = _sample_export()
        body = {"result": payload} if wrap_result else payload
        parser = parser_cls(component_settings=settings, environ={})

        with patch(f"{module}.requests.post", return_value=_fresh_json_response(body)):
            via_document = parser.parse_document(document)
            # WarpIngestParser.parse_pdf_bytes requires ``document``
            # (keyword-only, no default), unlike the chunked parsers.
            via_bytes = parser.parse_pdf_bytes(source, document=document)

        for key in EXPORT_KEYS:
            assert via_document[key] == via_bytes[key]
        # The service's export survives (chunked parsers prefix IDs, e.g. c0_).
        assert via_document["content"] == payload["content"]
        assert via_document["pawls_file_content"] == payload["pawls_file_content"]
        assert len(via_document["labelled_text"]) == len(payload["labelled_text"])


class TestSettingsResolution:
    """Port of ``test_settings_coercion_precedence_and_snapshot`` (the
    coercion/precedence half; the snapshot half is covered by
    ``test_component_base``)."""

    def test_explicit_over_env_and_values_are_coerced(self):
        parser = WarpIngestParser(
            component_settings={"request_timeout": "90"},
            environ={
                "WARP_INGEST_API_KEY": "private-key",
                "WARP_INGEST_PARSER_TIMEOUT": "70",
                "WARP_INGEST_DISABLE_OCR": "yes",
            },
        )
        # Explicit beats env, and the explicit string is coerced to int.
        assert parser.request_timeout == 90
        assert isinstance(parser.request_timeout, int)
        # Env-only values fill the gaps, coerced to the field type.
        assert parser.disable_ocr is True
        assert parser.api_key == "private-key"
        assert parser.title == "Warp-Ingest Parser (REST)"
