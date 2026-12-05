"""Secrets in component kwargs and settings never reach a log line or a repr.

Ported from OpenContracts' ``architecture/test_log_redaction.py``: the
component log-output and ``SECRET``-repr cases. OpenContracts' AST audit of
every log call is not ported; the cases here run the log lines themselves.
"""

import dataclasses
import logging
from dataclasses import dataclass, field
from unittest.mock import patch

import pytest
import requests

from doc_chipper.constants import PDF_MIME_TYPE, TEXT_MIME_TYPE
from doc_chipper.core.base_component import PipelineComponentBase
from doc_chipper.core.document import DocumentInput
from doc_chipper.core.exceptions import DocChipperError
from doc_chipper.core.settings_schema import PipelineSetting, SettingType, get_pipeline_setting
from doc_chipper.parsers.docling_parser_rest import DoclingParser
from doc_chipper.parsers.oc_text_parser import TxtParser
from doc_chipper.registry import ComponentKind, list_components
from doc_chipper.thumbnailers.pdf_thumbnailer import PdfThumbnailGenerator
from doc_chipper.thumbnailers.text_thumbnailer import TextThumbnailGenerator

SECRET = "sk-live-1234567890"
PDF = DocumentInput(data=b"%PDF-1.4", filename="a.pdf", mime_type=PDF_MIME_TYPE)
TXT = DocumentInput(data=b"One.\n\nTwo.", filename="a.txt", mime_type=TEXT_MIME_TYPE)


def _docling():
    parser = DoclingParser(component_settings={"service_url": "http://docling.invalid"})
    with patch(
        "doc_chipper.parsers.docling_parser_rest.requests.post",
        side_effect=requests.exceptions.Timeout("no network in tests"),
    ):
        parser._parse_single_chunk_impl(PDF, PDF.data, 0, 1, 0, api_key=SECRET)


def _text():
    TxtParser()._parse_document_impl(TXT, chunkers=[{"name": "paragraph"}], api_key=SECRET)


def _pdf_thumbnail():
    PdfThumbnailGenerator()._generate_thumbnail_impl(None, None, api_key=SECRET)


def _text_thumbnail():
    TextThumbnailGenerator()._generate_thumbnail_impl("hello", None, api_key=SECRET)


@pytest.mark.parametrize("run", [_docling, _text, _pdf_thumbnail, _text_thumbnail])
def test_component_does_not_log_secret_kwargs(run, caplog):
    caplog.set_level(logging.DEBUG, logger="doc_chipper")
    try:
        run()
    except DocChipperError:
        pass  # the kwargs line is logged before the stubbed service fails

    assert "kwargs" in caplog.text
    assert SECRET not in caplog.text


def _secret_field() -> object:
    """A SECRET setting declared the plain way, without ``repr=False``."""
    return field(
        default="",
        metadata={"pipeline_setting": PipelineSetting(setting_type=SettingType.SECRET)},
    )


def test_component_hides_secret_from_settings_repr():
    class Component(PipelineComponentBase):
        @dataclass
        class Settings:
            api_key: str = _secret_field()
            timeout: int = 30

    instance = Component.Settings(api_key=SECRET, timeout=5)

    assert repr(instance).endswith(".Settings(timeout=5)")
    assert instance.api_key == SECRET
    assert not dataclasses.fields(instance)[0].repr


def test_hand_written_settings_repr_is_left_alone():
    class Component(PipelineComponentBase):
        @dataclass(repr=False)
        class Settings:
            api_key: str = _secret_field()

            def __repr__(self) -> str:
                return "custom"

    assert repr(Component.Settings(api_key=SECRET)) == "custom"


def test_every_registered_component_hides_its_secrets():
    secret_fields = [
        (name, field_obj)
        for kind in ComponentKind
        for name, info in list_components(kind).items()
        if dataclasses.is_dataclass(info.load().Settings)
        for field_obj in dataclasses.fields(info.load().Settings)
        if (setting := get_pipeline_setting(field_obj)) is not None
        and setting.setting_type is SettingType.SECRET
    ]

    assert secret_fields, "no SECRET settings found: discovery broke"
    assert [name for name, field_obj in secret_fields if field_obj.repr] == []
