"""Tests for ``doc_chipper.pipeline``: the enricher chain and the full run.

The run_enrichers tests are ported from OpenContracts'
``test_enricher_pipeline.py``; the ``process_document`` wiring tests there map
onto ``run_pipeline`` here.
"""

from collections.abc import Mapping
from typing import Any, ClassVar, cast

import pytest

from doc_chipper.constants import TOKEN_LABEL
from doc_chipper.core.document import DocumentInput
from doc_chipper.core.enricher import BaseEnricher
from doc_chipper.core.exceptions import (
    ComponentNotFoundError,
    DocumentParsingError,
    FileConversionError,
)
from doc_chipper.core.file_converter import BaseFileConverter
from doc_chipper.core.file_types import FileTypeEnum
from doc_chipper.core.parser import BaseParser
from doc_chipper.core.thumbnailer import BaseThumbnailGenerator
from doc_chipper.pipeline import PipelineOptions, resolve_parser_name, run_enrichers, run_pipeline
from doc_chipper.types.dicts import OpenContractDocExport
from tests.helpers import make_test_pdf, pdf_document, text_document


class _MarkerEnricher(BaseEnricher):
    """Appends one identifiable marker entry to labelled_text."""

    title = "Marker Enricher"
    supported_file_types: ClassVar[list[FileTypeEnum]] = [FileTypeEnum.PDF]
    MARKER = "?"

    def _enrich_document_impl(self, document, export_data, **all_kwargs):
        entry = {
            "id": f"stub-{self.MARKER}",
            "annotationLabel": "STUB",
            "rawText": self.MARKER,
            "page": 0,
            "annotation_json": {},
            "parent_id": None,
            "annotation_type": TOKEN_LABEL,
            "structural": False,
        }
        new = dict(export_data)
        new["labelled_text"] = list(export_data.get("labelled_text", [])) + [entry]
        return cast(OpenContractDocExport, new)


class _EnricherA(_MarkerEnricher):
    MARKER = "A"


class _EnricherB(_MarkerEnricher):
    MARKER = "B"


class _BoomEnricher(BaseEnricher):
    title = "Boom Enricher"
    supported_file_types: ClassVar[list[FileTypeEnum]] = [FileTypeEnum.PDF]

    def _enrich_document_impl(self, document, export_data, **all_kwargs):
        raise RuntimeError("enricher boom")


class _NotAnEnricher:
    pass


class _StubParser(BaseParser):
    title = "Stub Parser"
    supported_file_types: ClassVar[list[FileTypeEnum]] = [FileTypeEnum.PDF]

    def _parse_document_impl(self, document, **all_kwargs):
        return cast(
            OpenContractDocExport,
            {
                "title": document.title,
                "content": "stub",
                "page_count": 1,
                "labelled_text": [],
                "kwargs_seen": sorted(all_kwargs),
            },
        )


class _StubConverter(BaseFileConverter):
    supported_extensions: ClassVar[list[str]] = ["doc"]

    def _convert_to_pdf_impl(self, file_bytes, filename, **all_kwargs):
        return make_test_pdf(1)


class _StubThumbnailer(BaseThumbnailGenerator):
    supported_file_types: ClassVar[list[FileTypeEnum]] = [FileTypeEnum.PDF]

    def _generate_thumbnail_impl(self, txt_content, pdf_bytes, **all_kwargs):
        return b"PNGDATA", "png"


class _BoomThumbnailer(BaseThumbnailGenerator):
    def _generate_thumbnail_impl(self, txt_content, pdf_bytes, **all_kwargs):
        raise RuntimeError("thumb boom")


_A_PATH = f"{__name__}._EnricherA"
_B_PATH = f"{__name__}._EnricherB"
_BOOM_PATH = f"{__name__}._BoomEnricher"
_PARSER_PATH = f"{__name__}._StubParser"
_CONVERTER_PATH = f"{__name__}._StubConverter"
_THUMB_PATH = f"{__name__}._StubThumbnailer"


def _markers(export: Mapping[str, Any]) -> list[str]:
    return [
        a["rawText"] for a in export.get("labelled_text", []) if a.get("annotationLabel") == "STUB"
    ]


def _pdf() -> DocumentInput:
    return pdf_document(make_test_pdf(1), title="Doc")


# --------------------------------------------------------------------------- #
# run_enrichers (ported)
# --------------------------------------------------------------------------- #
class TestRunEnrichers:
    def test_empty_list_returns_input_unchanged(self):
        export = cast(OpenContractDocExport, {"labelled_text": []})
        result, applied = run_enrichers([], _pdf(), export)
        assert result is export
        assert applied == []

    def test_chain_composes_in_order(self):
        result, applied = run_enrichers(
            [_A_PATH, _B_PATH], _pdf(), cast(OpenContractDocExport, {"labelled_text": []})
        )
        assert _markers(result) == ["A", "B"]
        assert applied == [_A_PATH, _B_PATH]

    def test_failing_enricher_is_isolated(self):
        warnings: list[str] = []
        result, applied = run_enrichers(
            [_A_PATH, _BOOM_PATH, _B_PATH],
            _pdf(),
            cast(OpenContractDocExport, {"labelled_text": []}),
            warnings=warnings,
        )
        assert _markers(result) == ["A", "B"]
        assert applied == [_A_PATH, _B_PATH]
        assert len(warnings) == 1 and "enricher boom" in warnings[0]

    def test_non_enricher_class_skipped(self):
        result, applied = run_enrichers(
            [f"{__name__}._NotAnEnricher", _A_PATH],
            _pdf(),
            cast(OpenContractDocExport, {"labelled_text": []}),
        )
        assert _markers(result) == ["A"]
        assert applied == [_A_PATH]

    def test_unresolvable_path_skipped(self):
        result, _ = run_enrichers(
            ["no.such.module.Enricher", _A_PATH],
            _pdf(),
            cast(OpenContractDocExport, {"labelled_text": []}),
        )
        assert _markers(result) == ["A"]

    def test_unsupported_file_type_skipped(self):
        result, applied = run_enrichers(
            [_A_PATH], text_document("hi"), cast(OpenContractDocExport, {"labelled_text": []})
        )
        assert _markers(result) == []
        assert applied == []

    def test_class_paths_refused_when_disallowed(self):
        warnings: list[str] = []
        _, applied = run_enrichers(
            [_A_PATH],
            _pdf(),
            cast(OpenContractDocExport, {"labelled_text": []}),
            options=PipelineOptions(allow_class_paths=False),
            warnings=warnings,
        )
        assert applied == []
        assert "Unknown enricher" in warnings[0]


# --------------------------------------------------------------------------- #
# run_pipeline (ports the process_document enrichment-wiring tests)
# --------------------------------------------------------------------------- #
class TestRunPipeline:
    def test_configured_enricher_runs(self):
        result = run_pipeline(_pdf(), PipelineOptions(parser=_PARSER_PATH, enrichers=[_A_PATH]))
        assert _markers(result.export) == ["A"]
        assert result.enrichers_applied == [_A_PATH]
        assert result.parser == _PARSER_PATH

    def test_no_enrichers_when_unconfigured(self):
        result = run_pipeline(_pdf(), PipelineOptions(parser=_PARSER_PATH))
        assert _markers(result.export) == []
        assert "enrich" not in result.timings

    def test_multiple_enrichers_chain_in_order(self):
        result = run_pipeline(
            _pdf(), PipelineOptions(parser=_PARSER_PATH, enrichers=[_B_PATH, _A_PATH])
        )
        assert _markers(result.export) == ["B", "A"]

    def test_failing_enricher_does_not_break_parsing(self):
        result = run_pipeline(
            _pdf(), PipelineOptions(parser=_PARSER_PATH, enrichers=[_BOOM_PATH, _A_PATH])
        )
        assert _markers(result.export) == ["A"]
        assert any("enricher boom" in w for w in result.warnings)

    def test_parser_kwargs_and_settings_reach_parser(self):
        result = run_pipeline(
            _pdf(),
            PipelineOptions(
                parser=_PARSER_PATH,
                parser_kwargs={"direct": 1},
                settings={_PARSER_PATH: {"configured": 2}},
            ),
        )
        assert result.export["kwargs_seen"] == ["configured", "direct"]

    def test_routes_by_file_type(self):
        doc = text_document("hello world")
        assert resolve_parser_name(doc, PipelineOptions()) == "text"
        result = run_pipeline(
            doc,
            PipelineOptions(settings={"text": {"chunkers": [{"name": "paragraph"}]}}),
        )
        assert result.parser == "text"
        assert result.export["content"] == "hello world"

    def test_unknown_mime_type_without_converter_is_permanent_error(self):
        doc = DocumentInput(data=b"x", filename="file.bin")
        with pytest.raises(DocumentParsingError) as excinfo:
            run_pipeline(doc)
        assert excinfo.value.is_transient is False

    def test_parser_rejecting_file_type_is_permanent_error(self):
        with pytest.raises(DocumentParsingError) as excinfo:
            run_pipeline(text_document("x"), PipelineOptions(parser=_PARSER_PATH))
        assert excinfo.value.is_transient is False

    def test_unknown_parser_name(self):
        with pytest.raises(ComponentNotFoundError):
            run_pipeline(_pdf(), PipelineOptions(parser="nope"))

    def test_converter_runs_before_parse_and_records_provenance(self):
        doc = DocumentInput(data=b"legacy", filename="old.doc", mime_type="application/msword")
        stages: list[str] = []
        result = run_pipeline(
            doc,
            PipelineOptions(parser=_PARSER_PATH, converter=_CONVERTER_PATH),
            progress=lambda stage, detail: stages.append(stage),
        )
        assert result.converted_by == _CONVERTER_PATH
        assert stages == ["converting", "parsing"]
        assert "convert" in result.timings
        assert result.converted_pdf is not None and result.converted_pdf.startswith(b"%PDF")

    def test_converter_skips_native_formats(self):
        result = run_pipeline(
            _pdf(), PipelineOptions(parser=_PARSER_PATH, converter=_CONVERTER_PATH)
        )
        assert result.converted_by is None
        assert result.converted_pdf is None

    def test_converter_that_cannot_handle_unknown_type_fails_permanently(self):
        doc = DocumentInput(data=b"x", filename="file.xyz")
        with pytest.raises(FileConversionError) as excinfo:
            run_pipeline(doc, PipelineOptions(converter=_CONVERTER_PATH))
        assert excinfo.value.is_transient is False

    def test_thumbnail_rendered(self):
        result = run_pipeline(
            _pdf(), PipelineOptions(parser=_PARSER_PATH, thumbnail=True, thumbnailer=_THUMB_PATH)
        )
        assert result.thumbnail == (b"PNGDATA", "png")

    def test_thumbnail_failure_is_a_warning(self):
        result = run_pipeline(
            _pdf(),
            PipelineOptions(
                parser=_PARSER_PATH, thumbnail=True, thumbnailer=f"{__name__}._BoomThumbnailer"
            ),
        )
        assert result.thumbnail is None
        assert any("thumb boom" in w for w in result.warnings)

    def test_no_thumbnailer_for_type_is_a_warning(self):
        result = run_pipeline(
            _pdf(),
            PipelineOptions(parser=_PARSER_PATH, thumbnail=True, default_thumbnailers={}),
        )
        assert result.thumbnail is None
        assert result.warnings == ["No thumbnailer for 'application/pdf'"]

    def test_progress_stages_reported(self):
        stages: list[str] = []
        run_pipeline(
            _pdf(),
            PipelineOptions(
                parser=_PARSER_PATH, enrichers=[_A_PATH], thumbnail=True, thumbnailer=_THUMB_PATH
            ),
            progress=lambda stage, detail: stages.append(stage),
        )
        assert stages == ["parsing", "enriching", "thumbnailing"]
