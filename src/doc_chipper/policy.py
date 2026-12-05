"""Per-request settings policy, shared by the job service and the extractor.

A request may override component settings, but under the ``"safe"`` policy it
may not set secrets or anything that changes where a component connects: a
caller could otherwise point a parser at an internal host (SSRF) or swap the
credentials a deployment configured.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Optional

from doc_chipper.core.settings_schema import SettingType
from doc_chipper.options import PipelineOptions
from doc_chipper.registry import ComponentKind, get_component_class

POLICIES = ("safe", "all", "none")

# Setting names containing these redirect a component's network traffic.
NETWORK_SETTING_MARKERS = ("url", "host", "endpoint", "base_uri", "address")
# Settings only the deployment may set: the image digest is recorded as
# provenance (a request must not relabel its output), and the expanders'
# decompression-bomb limits guard the process itself.
DEPLOYMENT_SETTINGS = frozenset({"service_image_digest", "max_children", "max_total_bytes"})
# Deployment settings that describe layout rather than output, so they stay
# out of the settings hash.
PROVENANCE_EXCLUDED_SETTINGS = frozenset({"service_image_digest"})


class SettingsRejected(ValueError):
    """A per-request settings override violates the configured policy."""


def is_network_setting(name: str) -> bool:
    """Whether a setting named ``name`` changes where a component connects."""
    lowered = name.lower()
    return any(marker in lowered for marker in NETWORK_SETTING_MARKERS)


def component_kinds(
    options: PipelineOptions, *, default_converter: Optional[str] = None
) -> dict[str, ComponentKind]:
    """Map every component a run may use to its kind.

    Components the request names explicitly are resolved now (registered
    names only when ``options.allow_class_paths`` is False), so a bad request
    fails before any work. The routed default parsers, thumbnailers and
    ``default_converter`` are added unresolved: settings may target them too.

    Raises:
        ComponentNotFoundError: For a requested name that does not resolve.
    """
    kinds: dict[str, ComponentKind] = {}
    requested: list[tuple[ComponentKind, Optional[str]]] = [
        (ComponentKind.PARSER, options.parser),
        (ComponentKind.CONVERTER, options.converter),
        (ComponentKind.THUMBNAILER, options.thumbnailer),
        (ComponentKind.EXPANDER, options.expander),
        *[(ComponentKind.ENRICHER, name) for name in options.enrichers],
    ]
    for kind, name in requested:
        if not name:
            continue
        get_component_class(kind, name, allow_class_paths=options.allow_class_paths)
        kinds[name] = kind
    for table, kind in (
        (options.default_parsers, ComponentKind.PARSER),
        (options.default_thumbnailers, ComponentKind.THUMBNAILER),
    ):
        for name in table.values():
            kinds.setdefault(name, kind)
    if default_converter:
        kinds.setdefault(default_converter, ComponentKind.CONVERTER)
    return kinds


def check_settings(
    settings: Mapping[str, Any], policy: str, kinds: Mapping[str, ComponentKind]
) -> None:
    """Validate per-request component settings against ``policy``.

    Args:
        settings: ``{component_name: {setting: value}}`` from the request.
        policy: ``"none"``, ``"safe"`` or ``"all"``.
        kinds: Which component kind each usable component is
            (see :func:`component_kinds`).

    Raises:
        SettingsRejected: On any violation.
        ComponentNotFoundError: If a component in ``kinds`` does not resolve.
    """
    if policy not in POLICIES:
        raise SettingsRejected(f"Unknown settings policy '{policy}'")
    if not settings:
        return
    if policy == "none":
        raise SettingsRejected("Per-job component settings are disabled on this service")
    for component, values in settings.items():
        if component not in kinds:
            raise SettingsRejected(f"Settings given for '{component}', which this job does not use")
        if not isinstance(values, dict):
            raise SettingsRejected(f"Settings for '{component}' must be an object")
        if policy == "all":
            continue
        cls = get_component_class(kinds[component], component, allow_class_paths=False)
        schema = cls.get_settings_schema()
        for name in values:
            info = schema.get(name)
            if info is None:
                raise SettingsRejected(f"'{component}' has no setting '{name}'")
            if info.get("type") == SettingType.SECRET.value:
                raise SettingsRejected(f"'{component}.{name}' is a secret setting")
            if is_network_setting(name):
                raise SettingsRejected(f"'{component}.{name}' changes where the service connects")
            if name in DEPLOYMENT_SETTINGS:
                raise SettingsRejected(f"'{component}.{name}' is fixed by the deployment")
