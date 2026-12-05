"""Component discovery and resolution.

Components are discovered through Python entry points, so a third-party
package can add a parser by declaring, in its own ``pyproject.toml``::

    [project.entry-points."doc_chipper.parsers"]
    my_parser = "my_pkg.parsers:MyParser"

Doc Chipper's built-in components register through the same groups (see this
repo's ``pyproject.toml``). Library callers may also resolve a component by its
dotted class path; the HTTP service only ever resolves registered names.
"""

from __future__ import annotations

import importlib
import logging
from dataclasses import dataclass
from enum import Enum
from functools import cache
from importlib.metadata import entry_points
from typing import Any, Optional

from doc_chipper.core.base_component import PipelineComponentBase
from doc_chipper.core.enricher import BaseEnricher
from doc_chipper.core.exceptions import ComponentNotFoundError
from doc_chipper.core.expander import BaseExpander
from doc_chipper.core.file_converter import BaseFileConverter
from doc_chipper.core.parser import BaseParser
from doc_chipper.core.stamper import BaseStamper
from doc_chipper.core.thumbnailer import BaseThumbnailGenerator

logger = logging.getLogger(__name__)


class ComponentKind(str, Enum):
    PARSER = "parsers"
    CONVERTER = "converters"
    THUMBNAILER = "thumbnailers"
    ENRICHER = "enrichers"
    EXPANDER = "expanders"
    STAMPER = "stampers"

    @property
    def entry_point_group(self) -> str:
        return f"doc_chipper.{self.value}"

    @property
    def base_class(self) -> type[PipelineComponentBase]:
        return _BASE_CLASSES[self]


_BASE_CLASSES: dict[ComponentKind, type[PipelineComponentBase]] = {
    ComponentKind.PARSER: BaseParser,
    ComponentKind.CONVERTER: BaseFileConverter,
    ComponentKind.THUMBNAILER: BaseThumbnailGenerator,
    ComponentKind.ENRICHER: BaseEnricher,
    ComponentKind.EXPANDER: BaseExpander,
    ComponentKind.STAMPER: BaseStamper,
}


@dataclass(frozen=True)
class ComponentInfo:
    """A registered component: its public name and (lazily loaded) class."""

    kind: ComponentKind
    name: str
    target: str  # "module:attr" entry-point value

    def load(self) -> type[PipelineComponentBase]:
        return _load_target(self.target, self.kind)

    def describe(self) -> dict[str, Any]:
        """Serializable metadata (class attributes + settings schema)."""
        cls = self.load()
        info: dict[str, Any] = {
            "name": self.name,
            "kind": self.kind.value,
            "class_path": f"{cls.__module__}.{cls.__name__}",
            "title": cls.title,
            "description": cls.description,
            "author": cls.author,
            "settings_schema": _public_schema(cls),
        }
        file_types = getattr(cls, "supported_file_types", None)
        if file_types is not None:
            info["supported_file_types"] = [ft.value for ft in file_types]
        extensions = getattr(cls, "supported_extensions", None)
        if extensions is not None:
            info["supported_extensions"] = list(extensions)
        mime_types = getattr(cls, "supported_mime_types", None)
        if mime_types is not None:
            info["supported_mime_types"] = list(mime_types)
        return info


def _public_schema(cls: type[PipelineComponentBase]) -> dict[str, dict[str, Any]]:
    """Settings schema minus defaults of secret fields.

    A component whose ``Settings`` cannot be introspected (e.g. a plugin with
    malformed field metadata) describes with an empty schema instead of
    raising, so one bad plugin cannot break the whole component catalog.
    """
    try:
        schema = cls.get_settings_schema()
    except Exception:
        logger.warning(
            "Could not extract settings schema for %s.%s; describing it without one",
            cls.__module__,
            cls.__name__,
            exc_info=True,
        )
        return {}
    public: dict[str, dict[str, Any]] = {}
    for name, info in schema.items():
        entry = {k: v for k, v in info.items() if k != "validation"}
        if entry.get("type") == "secret":
            entry.pop("default", None)
        public[name] = entry
    return public


def _load_target(target: str, kind: ComponentKind) -> type[PipelineComponentBase]:
    module_name, _, attr = target.partition(":")
    if not attr:
        module_name, _, attr = target.rpartition(".")
    try:
        module = importlib.import_module(module_name)
        cls = getattr(module, attr)
    except (ImportError, AttributeError, ValueError) as e:
        raise ComponentNotFoundError(f"Cannot load {kind.value} '{target}': {e}") from e
    if not (isinstance(cls, type) and issubclass(cls, kind.base_class)):
        raise ComponentNotFoundError(f"'{target}' is not a {kind.base_class.__name__} subclass")
    return cls


@cache
def _discover(kind: ComponentKind) -> dict[str, ComponentInfo]:
    found: dict[str, ComponentInfo] = {}
    for ep in entry_points(group=kind.entry_point_group):
        if ep.name in found:
            if found[ep.name].target == ep.value:
                continue  # same class registered twice (e.g. stale dist metadata)
            logger.warning(
                "Duplicate %s entry point '%s' (%s); keeping %s",
                kind.value,
                ep.name,
                ep.value,
                found[ep.name].target,
            )
            continue
        found[ep.name] = ComponentInfo(kind=kind, name=ep.name, target=ep.value)
    return found


def list_components(kind: ComponentKind) -> dict[str, ComponentInfo]:
    """All registered components of ``kind`` keyed by name."""
    return dict(_discover(kind))


def component_catalog() -> dict[str, list[dict[str, Any]]]:
    """Every registered component described, keyed by kind value.

    A component whose optional dependencies are missing is listed with an
    ``unavailable`` reason instead of its schema.
    """
    catalog: dict[str, list[dict[str, Any]]] = {}
    for kind in ComponentKind:
        entries = []
        for info in list_components(kind).values():
            try:
                entries.append(info.describe())
            except ComponentNotFoundError as e:
                entries.append({"name": info.name, "kind": kind.value, "unavailable": str(e)})
        catalog[kind.value] = entries
    return catalog


def refresh() -> None:
    """Forget cached discovery results (e.g. after installing a plugin)."""
    _discover.cache_clear()


def get_component_class(
    kind: ComponentKind, name: str, *, allow_class_paths: bool = True
) -> type[PipelineComponentBase]:
    """Resolve a component class by registered name or dotted class path.

    Args:
        kind: Component family.
        name: Registered entry-point name (``"docling"``) or, when
            ``allow_class_paths`` is True, a dotted path
            (``"my_pkg.parsers.MyParser"``).
        allow_class_paths: The HTTP service passes False so clients can only
            select vetted, registered components.

    Raises:
        ComponentNotFoundError: If nothing matches.
    """
    registered = _discover(kind)
    if name in registered:
        return registered[name].load()
    if allow_class_paths and "." in name:
        return _load_target(name, kind)
    raise ComponentNotFoundError(
        f"Unknown {kind.value[:-1]} '{name}'. Registered: {sorted(registered)}"
    )


def name_for_class(kind: ComponentKind, cls: type) -> Optional[str]:
    """Registered name of ``cls``, if it is registered."""
    target_path = f"{cls.__module__}.{cls.__name__}"
    for info in _discover(kind).values():
        module_name, _, attr = info.target.partition(":")
        if f"{module_name}.{attr}" == target_path:
            return info.name
    return None


def get_parser_class(name: str, **kwargs: Any) -> type[BaseParser]:
    return get_component_class(ComponentKind.PARSER, name, **kwargs)  # type: ignore[return-value]


def get_parser(name: str, component_settings: Optional[dict[str, Any]] = None) -> BaseParser:
    """Instantiate a parser by name or dotted class path."""
    return get_parser_class(name)(component_settings=component_settings)
