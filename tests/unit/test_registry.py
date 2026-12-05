"""Tests for entry-point discovery and component resolution.

Covers the intent of OpenContracts' ``FileConverterRegistryTestCase``
(discovery, metadata, lookup by name) against the entry-point registry that
replaces OpenContracts' module-scanning ``pipeline/registry.py``.
"""

import dataclasses
import json
import logging
from importlib.metadata import EntryPoint, entry_points

import pytest

from doc_chipper import registry as registry_module
from doc_chipper.constants import DEFAULT_PARSERS, DEFAULT_THUMBNAILERS
from doc_chipper.converters.gotenberg_converter import GotenbergFileConverter
from doc_chipper.core.exceptions import ComponentNotFoundError
from doc_chipper.core.file_types import FileTypeEnum
from doc_chipper.core.parser import BaseParser
from doc_chipper.parsers.oc_text_parser import TxtParser
from doc_chipper.registry import (
    ComponentInfo,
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
    ComponentKind.ENRICHER: {
        "pdf_outline",
        "repeated_header_footer",
        "hyphen_join",
        "language",
        "pdf_redaction",
        "docx_hidden_content",
    },
    ComponentKind.EXPANDER: {"zip", "email", "mbox", "msg", "pst"},
    ComponentKind.STAMPER: {"pdf", "docx", "image"},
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
    assert info["class_path"] == "doc_chipper.converters.gotenberg_converter.GotenbergFileConverter"
    assert set(info["settings_schema"]) == {
        "service_url",
        "request_timeout",
        "convert_extensions",
        "service_image_digest",
    }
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
        get_component_class(ComponentKind.PARSER, "doc_chipper.parsers.oc_text_parser.TxtParser")
        is TxtParser
    )
    assert get_component_class(ComponentKind.CONVERTER, "gotenberg") is GotenbergFileConverter


def test_class_paths_can_be_disallowed():
    with pytest.raises(ComponentNotFoundError):
        get_component_class(
            ComponentKind.PARSER,
            "doc_chipper.parsers.oc_text_parser.TxtParser",
            allow_class_paths=False,
        )


def test_unknown_name_lists_registered():
    with pytest.raises(ComponentNotFoundError, match="Registered"):
        get_component_class(ComponentKind.PARSER, "nope")


def test_wrong_kind_rejected():
    with pytest.raises(ComponentNotFoundError, match="BaseParser"):
        get_component_class(
            ComponentKind.PARSER,
            "doc_chipper.converters.gotenberg_converter.GotenbergFileConverter",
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
    import doc_chipper

    assert isinstance(doc_chipper.get_parser("markdown"), BaseParser)


def test_refresh_rediscovers():
    before = list_components(ComponentKind.PARSER)
    refresh()
    assert list_components(ComponentKind.PARSER).keys() == before.keys()


# ---------------------------------------------------------------------------
# Ported from OpenContracts' test_pipeline_registry.py / test_pipeline_utils.py
# ---------------------------------------------------------------------------
#
# OC scanned packages for subclasses and exposed ``get_components_by_mimetype``
# / ``get_parsers_for_filetype`` / ``get_metadata_for_component``. Doc Chipper
# discovers through entry points and exposes type support via each class's
# ``supported_file_types`` (surfaced by ``ComponentInfo.describe()``), so the
# equivalents below filter ``describe()`` output and inject fake entry points.


def _names_supporting(kind: ComponentKind, file_type: str) -> set[str]:
    return {
        name
        for name, info in list_components(kind).items()
        if file_type in info.describe().get("supported_file_types", [])
    }


def test_parsers_filtered_by_pdf_file_type():
    """OC ``get_parsers_for_filetype("pdf")``: PDF parsers are discoverable."""
    assert {"docling", "llamaparse", "warp_ingest"} <= _names_supporting(
        ComponentKind.PARSER, "pdf"
    )
    assert "text" not in _names_supporting(ComponentKind.PARSER, "pdf")


def test_filter_by_unknown_file_type_is_empty():
    """OC ``get_parsers_for_filetype("application/unknown") == []``."""
    for kind in (ComponentKind.PARSER, ComponentKind.THUMBNAILER, ComponentKind.ENRICHER):
        assert _names_supporting(kind, "application/unknown") == set()


def test_pdf_outline_enricher_registered_for_pdf():
    """OC ``TestEnricherRegistry``: the outline enricher is discovered for PDF."""
    assert "pdf_outline" in _names_supporting(ComponentKind.ENRICHER, "pdf")
    info = list_components(ComponentKind.ENRICHER)["pdf_outline"]
    assert info.kind is ComponentKind.ENRICHER
    assert info.describe()["supported_file_types"] == ["pdf"]


@pytest.mark.parametrize("file_type", list(FileTypeEnum))
def test_every_file_type_has_a_default_parser_that_supports_it(file_type):
    """OC ``get_supported_mime_types`` parser stage coverage: every known file
    type routes to a registered parser that declares support for it."""
    name = DEFAULT_PARSERS[file_type.value]
    cls = get_component_class(ComponentKind.PARSER, name)
    assert file_type in cls.supported_file_types


@pytest.mark.parametrize("file_type", list(FileTypeEnum))
def test_every_file_type_has_a_default_thumbnailer_that_supports_it(file_type):
    """OC ``get_supported_mime_types`` thumbnailer stage coverage."""
    name = DEFAULT_THUMBNAILERS[file_type.value]
    cls = get_component_class(ComponentKind.THUMBNAILER, name)
    assert file_type in cls.supported_file_types


@pytest.mark.parametrize("kind", list(ComponentKind))
def test_describe_structure_is_json_serializable(kind):
    """OC ``PipelineComponentDefinition.to_dict``: each builtin describes with
    the expected keys, and the result is JSON-safe (the service returns it)."""
    for name, info in list_components(kind).items():
        described = info.describe()
        assert described["name"] == name
        assert described["kind"] == kind.value
        for key in ("class_path", "title", "description", "author", "settings_schema"):
            assert key in described
        json.dumps(described)


def test_describe_empty_schema_without_settings():
    """OC ``test_to_dict_empty_settings_schema``."""
    info = ComponentInfo(
        kind=ComponentKind.PARSER, name="plugin", target="tests.unit.test_registry:PluginParser"
    )
    assert info.describe()["settings_schema"] == {}


def test_component_info_is_frozen():
    """OC ``test_frozen_dataclass``."""
    info = list_components(ComponentKind.PARSER)["text"]
    with pytest.raises(dataclasses.FrozenInstanceError):
        info.name = "changed"  # type: ignore[misc]


def test_list_components_returns_a_copy():
    listing = list_components(ComponentKind.PARSER)
    listing.pop("text")
    assert "text" in list_components(ComponentKind.PARSER)


def test_discovery_is_cached_until_refresh(monkeypatch):
    """OC ``test_caching_is_effective``: entry points are scanned once."""
    calls = []

    def counting_entry_points(*, group):
        calls.append(group)
        return entry_points(group=group)

    refresh()
    monkeypatch.setattr(registry_module, "entry_points", counting_entry_points)
    try:
        get_component_class(ComponentKind.PARSER, "text")
        get_component_class(ComponentKind.PARSER, "docling")
        list_components(ComponentKind.PARSER)
        assert calls == ["doc_chipper.parsers"]
        refresh()
        list_components(ComponentKind.PARSER)
        assert calls == ["doc_chipper.parsers", "doc_chipper.parsers"]
    finally:
        monkeypatch.undo()
        refresh()


# --- Third-party plugin discovery (OC's temp-component tests) ---------------


class PluginParser(BaseParser):
    """A stand-in third-party parser registered via a fake entry point."""

    title = "Test Parser"
    description = "A test parser for unit testing."
    author = "Test Author"
    supported_file_types = [FileTypeEnum.PDF]

    def _parse_document_impl(self, document, **all_kwargs):  # pragma: no cover
        return None


class OtherPluginParser(PluginParser):
    title = "Other Test Parser"


class BrokenSchemaParser(PluginParser):
    """A plugin whose Settings metadata is malformed (not a PipelineSetting)."""

    @dataclasses.dataclass
    class Settings:
        api_key: str = dataclasses.field(
            default="", metadata={"pipeline_setting": "not-a-PipelineSetting"}
        )


def _fake_entry_point(name: str, value: str, group: str = "doc_chipper.parsers") -> EntryPoint:
    return EntryPoint(name=name, value=value, group=group)


@pytest.fixture
def fake_plugins(monkeypatch):
    """Install fake ``doc_chipper.parsers`` entry points; restore real discovery after."""

    def install(*eps: EntryPoint):
        def fake_entry_points(*, group):
            if group == "doc_chipper.parsers":
                return list(eps)
            return entry_points(group=group)

        refresh()
        monkeypatch.setattr(registry_module, "entry_points", fake_entry_points)

    yield install
    monkeypatch.undo()
    refresh()


def test_plugin_parser_discovered_and_resolvable(fake_plugins):
    """OC ``test_get_all_parsers`` / ``test_get_component_by_name`` for a
    newly added component: an installed plugin is discovered by name."""
    fake_plugins(_fake_entry_point("test_parser", "tests.unit.test_registry:PluginParser"))
    assert set(list_components(ComponentKind.PARSER)) == {"test_parser"}
    assert get_component_class(ComponentKind.PARSER, "test_parser") is PluginParser
    assert name_for_class(ComponentKind.PARSER, PluginParser) == "test_parser"
    assert "test_parser" in _names_supporting(ComponentKind.PARSER, "pdf")


def test_plugin_metadata(fake_plugins):
    """OC ``test_get_metadata_for_component`` / ``..._by_component_name``."""
    fake_plugins(_fake_entry_point("test_parser", "tests.unit.test_registry:PluginParser"))
    metadata = list_components(ComponentKind.PARSER)["test_parser"].describe()
    assert metadata["title"] == "Test Parser"
    assert metadata["description"] == "A test parser for unit testing."
    assert metadata["author"] == "Test Author"
    assert metadata["supported_file_types"] == ["pdf"]
    assert metadata["class_path"] == "tests.unit.test_registry.PluginParser"


def test_duplicate_entry_point_keeps_first(fake_plugins, caplog):
    fake_plugins(
        _fake_entry_point("test_parser", "tests.unit.test_registry:PluginParser"),
        _fake_entry_point("test_parser", "tests.unit.test_registry:OtherPluginParser"),
    )
    with caplog.at_level(logging.WARNING, logger="doc_chipper.registry"):
        resolved = get_component_class(ComponentKind.PARSER, "test_parser")
    assert resolved is PluginParser
    assert "Duplicate parsers entry point 'test_parser'" in caplog.text


def test_non_parser_plugin_rejected_on_load(fake_plugins):
    fake_plugins(
        _fake_entry_point(
            "bogus", "doc_chipper.converters.gotenberg_converter:GotenbergFileConverter"
        )
    )
    with pytest.raises(ComponentNotFoundError, match="BaseParser"):
        get_component_class(ComponentKind.PARSER, "bogus")


def test_describe_survives_broken_settings_schema(caplog):
    """OC ``test_create_definition_handles_settings_schema_exception``: a
    plugin whose Settings cannot be introspected still describes (with an
    empty schema) instead of raising and breaking the component catalog."""
    info = ComponentInfo(
        kind=ComponentKind.PARSER,
        name="broken",
        target="tests.unit.test_registry:BrokenSchemaParser",
    )
    with caplog.at_level(logging.WARNING, logger="doc_chipper.registry"):
        described = info.describe()
    assert described["settings_schema"] == {}
    assert described["name"] == "broken"
    assert described["title"] == "Test Parser"
    assert "BrokenSchemaParser" in caplog.text
