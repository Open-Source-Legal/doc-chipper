"""``PipelineOptions.from_dict`` and the per-request settings policy in core."""

import pytest

from doc_chipper.core.exceptions import ComponentNotFoundError
from doc_chipper.options import InvalidOptions, PipelineOptions
from doc_chipper.policy import (
    SettingsRejected,
    check_settings,
    component_kinds,
    is_network_setting,
)
from doc_chipper.registry import ComponentKind


def test_from_dict_defaults():
    options = PipelineOptions.from_dict(None)
    assert options == PipelineOptions(allow_class_paths=False)


def test_from_dict_reads_request_fields_only():
    options = PipelineOptions.from_dict(
        {
            "parser": "text",
            "enrichers": ["pdf_outline"],
            "thumbnail": True,
            "settings": {"text": {"chunkers": []}},
            "parser_kwargs": {"a": 1},
        },
        default_converter="gotenberg",
        default_parsers={"pdf": "warp_ingest"},
    )
    assert options.parser == "text"
    assert options.converter == "gotenberg"
    assert options.enrichers == ["pdf_outline"]
    assert options.thumbnail is True
    assert options.settings == {"text": {"chunkers": []}}
    assert options.parser_kwargs == {"a": 1}
    assert options.default_parsers == {"pdf": "warp_ingest"}
    assert options.allow_class_paths is False


def test_from_dict_explicit_converter_beats_default():
    options = PipelineOptions.from_dict({"converter": "other"}, default_converter="gotenberg")
    assert options.converter == "other"


@pytest.mark.parametrize(
    "data, match",
    [
        ({"allow_class_paths": True}, "Unknown option"),
        ({"default_parsers": {"pdf": "x"}}, "Unknown option"),
        ({"parser": 3}, "'parser' must be a string"),
        ({"enrichers": "pdf_outline"}, "'enrichers' must be a list"),
        ({"enrichers": [1]}, "list of strings"),
        ({"thumbnail": "yes"}, "'thumbnail' must be a boolean"),
        ({"settings": {"text": "x"}}, "must be an object"),
        ({"parser_kwargs": []}, "'parser_kwargs' must be an object"),
    ],
)
def test_from_dict_rejects_malformed(data, match):
    with pytest.raises(InvalidOptions, match=match):
        PipelineOptions.from_dict(data)


def test_invalid_options_is_a_value_error():
    # classify_error treats ValueError as permanent.
    assert issubclass(InvalidOptions, ValueError)


def test_is_network_setting():
    assert is_network_setting("service_url")
    assert is_network_setting("API_HOST")
    assert not is_network_setting("force_ocr")


def test_component_kinds_resolves_requested_and_adds_defaults():
    options = PipelineOptions.from_dict({"parser": "docling", "enrichers": ["pdf_outline"]})
    kinds = component_kinds(options, default_converter="gotenberg")
    assert kinds["docling"] is ComponentKind.PARSER
    assert kinds["pdf_outline"] is ComponentKind.ENRICHER
    assert kinds["text"] is ComponentKind.PARSER  # routed default
    assert kinds["pdf"] is ComponentKind.THUMBNAILER
    assert kinds["gotenberg"] is ComponentKind.CONVERTER


def test_component_kinds_refuses_class_paths_when_disallowed():
    options = PipelineOptions.from_dict({"parser": "doc_chipper.parsers.oc_text_parser.TxtParser"})
    with pytest.raises(ComponentNotFoundError):
        component_kinds(options)


def test_check_settings_matches_service_policy():
    kinds = {"docling": ComponentKind.PARSER}
    check_settings({"docling": {"force_ocr": True}}, "safe", kinds)
    with pytest.raises(SettingsRejected, match="connects"):
        check_settings({"docling": {"service_url": "http://x"}}, "safe", kinds)
    with pytest.raises(SettingsRejected, match="Unknown settings policy"):
        check_settings({}, "lax", kinds)


def test_service_security_reexports_core_policy():
    from doc_chipper.service import security

    assert security.JobSettingsRejected is SettingsRejected
    assert security.check_job_settings is check_settings


@pytest.mark.parametrize("name", ["service_image_digest", "max_children", "max_total_bytes"])
def test_deployment_settings_are_refused_under_safe(name):
    kinds = {"zip": ComponentKind.EXPANDER, "docling": ComponentKind.PARSER}
    component = "docling" if name == "service_image_digest" else "zip"
    with pytest.raises(SettingsRejected, match="fixed by the deployment"):
        check_settings({component: {name: 1}}, "safe", kinds)
