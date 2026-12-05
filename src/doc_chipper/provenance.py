"""What produced an extraction (G5): component identities and a settings hash.

``settings_hash`` is a SHA-256 over canonical JSON (sorted keys, no
whitespace) of the following:

- each component used, keyed by role, with its fully resolved settings
  (explicit → env → default);
- the parser kwargs;
- the ordered enricher list.

Two kinds of settings are left out:

- **Secrets.** They change who may call a service, not what it returns.
- **Deployment layout.** URL, host and endpoint fields (the ones the ``safe``
  policy refuses) and ``service_image_digest``. Identical output should hash
  the same whichever sidecar hostname served it. A parser service's identity
  comes from its image digest in ``service_images`` instead.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
from typing import Any, Optional

import doc_chipper
from doc_chipper.core.base_component import PipelineComponentBase
from doc_chipper.core.settings_schema import SettingType
from doc_chipper.extraction import Provenance
from doc_chipper.policy import PROVENANCE_EXCLUDED_SETTINGS, is_network_setting

# role ("parser", "converter", "enricher.0", "thumbnailer") -> (name, instance)
UsedComponents = dict[str, tuple[str, PipelineComponentBase]]


def _identity(name: str, component: PipelineComponentBase) -> str:
    cls = type(component)
    return f"{name}={cls.__module__}:{cls.__qualname__}"


def hashable_settings(component: PipelineComponentBase) -> dict[str, Any]:
    """Resolved settings minus secrets and deployment-layout fields."""
    resolved: dict[str, Any] = {}
    settings = component.settings
    if settings is not None and dataclasses.is_dataclass(settings):
        resolved = dataclasses.asdict(settings)
    else:
        resolved = component.get_component_settings()
    try:
        schema = type(component).get_settings_schema()
    except Exception:
        schema = {}
    return {
        key: value
        for key, value in resolved.items()
        if schema.get(key, {}).get("type") != SettingType.SECRET.value
        and not is_network_setting(key)
        and key not in PROVENANCE_EXCLUDED_SETTINGS
    }


def settings_hash(used: UsedComponents, parser_kwargs: dict[str, Any], enrichers: list[str]) -> str:
    payload = {
        "components": {
            role: {
                "component": _identity(name, component),
                "settings": hashable_settings(component),
            }
            for role, (name, component) in used.items()
        },
        "parser_kwargs": parser_kwargs,
        "enrichers": list(enrichers),
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=repr)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _service_image(component: PipelineComponentBase) -> Optional[str]:
    digest = getattr(component.settings, "service_image_digest", None)
    return digest or None


def build_provenance(
    used: UsedComponents, parser_kwargs: dict[str, Any], enrichers: list[str]
) -> Provenance:
    service_images: dict[str, str] = {}
    for name, component in used.values():
        digest = _service_image(component)
        if digest:
            service_images[name] = digest
    return Provenance(
        doc_chipper_version=doc_chipper.__version__,
        components={role: _identity(name, c) for role, (name, c) in used.items()},
        service_images=service_images,
        settings_hash=settings_hash(used, parser_kwargs, enrichers),
    )
