"""Tests for entry-point discovery and component resolution.

Covers the intent of OpenContracts' ``FileConverterRegistryTestCase``
(discovery, metadata, lookup by name) against the entry-point registry that
replaces OpenContracts' module-scanning ``pipeline/registry.py``.
"""

import pytest

from gremlins.converters.gotenberg_converter import GotenbergFileConverter
from gremlins.core.exceptions import ComponentNotFoundError
from gremlins.core.parser import BaseParser
from gremlins.parsers.oc_text_parser import TxtParser
from gremlins.registry import (
    ComponentKind,
    get_component_class,
    get_parser,
    list_components,
    name_for_class,
    refresh,
)

BUILTINS = {
    ComponentKind.PARSER: {"docling", "llamaparse", "warp_ingest", "docxodus", "text", "markdown"},
    ComponentKind.CONVERTER: {"gotenberg"},
    ComponentKind.THUMBNAILER: {"pdf", "text", "docx"},
    ComponentKind.ENRICHER: {"pdf_outline"},
}


@pytest.mark.parametrize("kind", list(ComponentKind))
def test_builtins_discovered(kind):
    assert BUILTINS[kind] <= set(list_components(kind))


@pytest.mark.parametrize("kind", list(ComponentKind))
def test_every_builtin_loads_as_its_kind(kind):
    for info in list_components(kind).values():
        cls = info.load()
        assert issubclass(cls, kind.base_class)


def test_describe_includes_schema_and_types():
    info = list_components(ComponentKind.CONVERTER)["gotenberg"].describe()
    assert info["class_path"] == "gremlins.converters.gotenberg_converter.GotenbergFileConverter"
    assert set(info["settings_schema"]) == {"service_url", "request_timeout", "convert_extensions"}
    assert "doc" in info["supported_extensions"]


def test_describe_hides_secret_defaults():
    schema = list_components(ComponentKind.PARSER)["llamaparse"].describe()["settings_schema"]
    assert schema["api_key"]["type"] == "secret"
    assert "default" not in schema["api_key"]


def test_parser_file_types_listed():
    info = list_components(ComponentKind.PARSER)["text"].describe()
    assert info["supported_file_types"] == ["txt"]


def test_resolve_by_name_and_class_path():
    assert get_component_class(ComponentKind.PARSER, "text") is TxtParser
    assert (
        get_component_class(ComponentKind.PARSER, "gremlins.parsers.oc_text_parser.TxtParser")
        is TxtParser
    )
    assert get_component_class(ComponentKind.CONVERTER, "gotenberg") is GotenbergFileConverter


def test_class_paths_can_be_disallowed():
    with pytest.raises(ComponentNotFoundError):
        get_component_class(
            ComponentKind.PARSER,
            "gremlins.parsers.oc_text_parser.TxtParser",
            allow_class_paths=False,
        )


def test_unknown_name_lists_registered():
    with pytest.raises(ComponentNotFoundError, match="Registered"):
        get_component_class(ComponentKind.PARSER, "nope")


def test_wrong_kind_rejected():
    with pytest.raises(ComponentNotFoundError, match="BaseParser"):
        get_component_class(
            ComponentKind.PARSER, "gremlins.converters.gotenberg_converter.GotenbergFileConverter"
        )


def test_missing_module_rejected():
    with pytest.raises(ComponentNotFoundError):
        get_component_class(ComponentKind.PARSER, "no.such.Module")


def test_name_for_class():
    assert name_for_class(ComponentKind.PARSER, TxtParser) == "text"
    assert name_for_class(ComponentKind.PARSER, BaseParser) is None


def test_get_parser_passes_settings():
    parser = get_parser("text", {"chunkers": [{"name": "paragraph"}]})
    assert isinstance(parser, TxtParser)
    assert parser.get_component_settings()["chunkers"] == [{"name": "paragraph"}]


def test_top_level_get_parser():
    import gremlins

    assert isinstance(gremlins.get_parser("markdown"), BaseParser)


def test_refresh_rediscovers():
    before = list_components(ComponentKind.PARSER)
    refresh()
    assert list_components(ComponentKind.PARSER).keys() == before.keys()
