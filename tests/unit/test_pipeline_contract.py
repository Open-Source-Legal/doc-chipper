"""Pipeline behaviour behind the Extraction contract: diagnostics (G2),
provenance and settings hash (G5), and output-shape options (G6)."""

import base64
import hashlib
import io
from dataclasses import dataclass, field
from typing import ClassVar, cast

import pytest
from pypdf import PdfWriter

from doc_chipper.core.enricher import BaseEnricher
from doc_chipper.core.exceptions import DocumentParsingError
from doc_chipper.core.file_types import FileTypeEnum
from doc_chipper.core.parser import BaseParser
from doc_chipper.core.settings_schema import (
    PipelineSetting,
    SettingType,
    service_image_digest_setting,
)
from doc_chipper.core.thumbnailer import BaseThumbnailGenerator
from doc_chipper.extraction import Diagnostic
from doc_chipper.options import PipelineOptions
from doc_chipper.pipeline import run_pipeline
from doc_chipper.types.dicts import OpenContractDocExport
from doc_chipper.utils.pdf_checks import inspect_pdf
from tests.helpers import make_test_pdf, pdf_document

PNG = b"\x89PNG-bytes"


def _pdf_export(**extra) -> OpenContractDocExport:
    return cast(
        OpenContractDocExport,
        {
            "title": "",
            "content": "Hello world",
            "page_count": 1,
            "pawls_file_content": [
                {
                    "page": {"width": 612, "height": 792, "index": 0},
                    "tokens": [
                        {"x": 1, "y": 1, "width": 5, "height": 5, "text": "Hello"},
                        {"x": 7, "y": 1, "width": 5, "height": 5, "text": "world"},
                        {
                            "x": 0,
                            "y": 10,
                            "width": 50,
                            "height": 50,
                            "text": "",
                            "is_image": True,
                            "format": "png",
                            "content_hash": hashlib.sha256(PNG).hexdigest(),
                            "base64_data": base64.b64encode(PNG).decode(),
                        },
                    ],
                }
            ],
            "labelled_text": [],
            **extra,
        },
    )


class ReportingParser(BaseParser):
    supported_file_types: ClassVar[list[FileTypeEnum]] = [FileTypeEnum.PDF]

    @dataclass
    class Settings:
        mode: str = field(
            default="fast",
            metadata={
                "pipeline_setting": PipelineSetting(
                    setting_type=SettingType.OPTIONAL, env_var="REPORTING_MODE"
                )
            },
        )
        api_key: str = field(
            default="",
            metadata={"pipeline_setting": PipelineSetting(setting_type=SettingType.SECRET)},
        )
        service_url: str = field(
            default="http://a",
            metadata={"pipeline_setting": PipelineSetting(setting_type=SettingType.OPTIONAL)},
        )
        service_image_digest: str = service_image_digest_setting("REPORTING_DIGEST")

    def _parse_document_impl(self, document, **all_kwargs):
        self.report("ocr_low_confidence", "page 1 OCR below threshold", page=0)
        return _pdf_export()


class FailingReportingParser(BaseParser):
    supported_file_types: ClassVar[list[FileTypeEnum]] = [FileTypeEnum.PDF]

    def _parse_document_impl(self, document, **all_kwargs):
        self.report("partial", "gave up on page 2", page=1)
        raise DocumentParsingError("service said 422", is_transient=False)


class BoomEnricher(BaseEnricher):
    def _enrich_document_impl(self, document, export_data, **all_kwargs):
        raise RuntimeError("enricher boom")


class SeeingEnricher(BaseEnricher):
    """Records the export shape it was given."""

    seen: ClassVar[list] = []

    def _enrich_document_impl(self, document, export_data, **all_kwargs):
        SeeingEnricher.seen.append(export_data["pawls_file_content"])
        return export_data


class BoomThumbnailer(BaseThumbnailGenerator):
    def _generate_thumbnail_impl(self, txt_content, pdf_bytes, **all_kwargs):
        raise RuntimeError("thumb boom")


PARSER = f"{__name__}.ReportingParser"
FAILING = f"{__name__}.FailingReportingParser"


def _run(**options):
    return run_pipeline(pdf_document(make_test_pdf(1)), PipelineOptions(parser=PARSER, **options))


def _encrypted_pdf(user_password: str) -> bytes:
    writer = PdfWriter()
    writer.add_blank_page(width=100, height=100)
    writer.encrypt(user_password=user_password, owner_password="owner", algorithm="RC4-128")
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


# --------------------------------------------------------------------------- #
# Diagnostics
# --------------------------------------------------------------------------- #
def test_component_reports_are_collected_and_tagged():
    result = _run()
    assert result.diagnostics == [
        Diagnostic("ocr_low_confidence", "page 1 OCR below threshold", page=0, component=PARSER)
    ]


def test_enricher_and_thumbnailer_failures_are_partial_diagnostics():
    result = _run(
        enrichers=[f"{__name__}.BoomEnricher"],
        thumbnail=True,
        thumbnailer=f"{__name__}.BoomThumbnailer",
    )
    partial = [d for d in result.diagnostics if d.code == "partial"]
    assert [d.component for d in partial] == [
        f"{__name__}.BoomEnricher",
        f"{__name__}.BoomThumbnailer",
    ]
    assert len(result.warnings) == 2


def test_fatal_errors_carry_the_diagnostics_collected_so_far():
    with pytest.raises(DocumentParsingError) as excinfo:
        run_pipeline(pdf_document(make_test_pdf(1)), PipelineOptions(parser=FAILING))
    assert [d.code for d in excinfo.value.diagnostics] == ["partial"]
    assert excinfo.value.diagnostics[0].component == FAILING


def test_unroutable_type_is_unsupported():
    from doc_chipper.core.document import DocumentInput

    with pytest.raises(DocumentParsingError) as excinfo:
        run_pipeline(DocumentInput(data=b"x", filename="a.xyz"))
    assert excinfo.value.code == "unsupported"


def test_encrypted_pdf_fails_permanently_before_parsing():
    with pytest.raises(DocumentParsingError) as excinfo:
        run_pipeline(pdf_document(_encrypted_pdf("secret")), PipelineOptions(parser=PARSER))
    assert excinfo.value.code == "encrypted"
    assert excinfo.value.is_transient is False


def test_permission_only_encryption_still_parses():
    result = run_pipeline(pdf_document(_encrypted_pdf("")), PipelineOptions(parser=PARSER))
    assert result.export["content"] == "Hello world"


def test_unreadable_pdf_is_corrupt_only_if_the_parser_also_fails():
    garbage = pdf_document(b"%PDF-1.7 truncated garbage")
    # A parser that copes: no error, no code.
    assert run_pipeline(garbage, PipelineOptions(parser=PARSER)).export
    with pytest.raises(DocumentParsingError) as excinfo:
        run_pipeline(garbage, PipelineOptions(parser=FAILING))
    assert excinfo.value.code == "corrupt"


@pytest.mark.parametrize(
    "data, expected",
    [
        (make_test_pdf(1), None),
        (b"not a pdf at all", "corrupt"),
        (_encrypted_pdf("pw"), "encrypted"),
        (_encrypted_pdf(""), None),
    ],
)
def test_inspect_pdf(data, expected):
    assert inspect_pdf(data) == expected


# --------------------------------------------------------------------------- #
# Provenance and settings hash
# --------------------------------------------------------------------------- #
def test_provenance_identifies_components():
    result = _run(enrichers=[f"{__name__}.SeeingEnricher"])
    provenance = result.provenance
    assert provenance.components == {
        "parser": f"{PARSER}={__name__}:ReportingParser",
        "enricher.0": f"{__name__}.SeeingEnricher={__name__}:SeeingEnricher",
    }
    assert provenance.doc_chipper_version
    assert len(provenance.settings_hash) == 64
    assert provenance.service_images == {}


def test_settings_hash_is_stable_and_tracks_output_relevant_settings(monkeypatch):
    base = _run().provenance.settings_hash
    assert _run().provenance.settings_hash == base
    # Order of settings and kwargs does not matter.
    a = _run(parser_kwargs={"x": 1, "y": 2}).provenance.settings_hash
    b = _run(parser_kwargs={"y": 2, "x": 1}).provenance.settings_hash
    assert a == b != base
    # A non-secret setting changes it, whether explicit or from the environment.
    assert _run(settings={PARSER: {"mode": "accurate"}}).provenance.settings_hash != base
    monkeypatch.setenv("REPORTING_MODE", "accurate")
    assert _run().provenance.settings_hash != base
    monkeypatch.delenv("REPORTING_MODE")
    # Secrets, endpoints and the image digest do not.
    for override in ({"api_key": "k"}, {"service_url": "http://b"}, {"service_image_digest": "d"}):
        assert _run(settings={PARSER: override}).provenance.settings_hash == base


def test_service_image_digest_is_recorded(monkeypatch):
    monkeypatch.setenv("REPORTING_DIGEST", "sha256:abc")
    assert _run().provenance.service_images == {PARSER: "sha256:abc"}


# --------------------------------------------------------------------------- #
# Output shape
# --------------------------------------------------------------------------- #
def test_defaults_keep_the_classic_export():
    result = _run()
    tokens = result.export["pawls_file_content"][0]["tokens"]
    assert "base64_data" in tokens[2]
    assert "char_start" not in tokens[0]
    assert result.images == {}


def test_separate_images_compact_pawls_and_offsets():
    SeeingEnricher.seen.clear()
    result = _run(
        enrichers=[f"{__name__}.SeeingEnricher"],
        images="separate",
        compact_pawls=True,
        token_offsets=True,
    )
    png_hash = hashlib.sha256(PNG).hexdigest()
    assert result.images[png_hash].data == PNG
    pawls = result.export["pawls_file_content"]
    assert pawls["v"] == 2
    page = pawls["p"][0]
    assert page["o"] == [0, 6, None]
    assert page["t"][2][5]["p"] == f"doc-chipper-image:{png_hash}"
    assert "b64" not in page["t"][2][5]
    # Enrichers saw the full, inline export (with offsets already assigned).
    seen = SeeingEnricher.seen[0]
    assert isinstance(seen, list) and "base64_data" in seen[0]["tokens"][2]
    assert seen[0]["tokens"][1]["char_start"] == 6


def test_malformed_encrypt_dictionary_lets_the_parser_try(monkeypatch):
    from pypdf import PdfReader

    monkeypatch.setattr(
        PdfReader, "decrypt", lambda self, pw: (_ for _ in ()).throw(KeyError("/R"))
    )
    assert inspect_pdf(_encrypted_pdf("pw")) is None
