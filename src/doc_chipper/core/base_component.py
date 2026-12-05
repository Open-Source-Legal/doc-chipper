"""Base class for every Doc Chipper pipeline component.

Components declare a nested ``Settings`` dataclass describing their
configuration. Values resolve, per field, in this order:

1. The explicit ``component_settings`` mapping passed to the constructor
   (per-job overrides arrive this way from the service API).
2. The environment variable named by the field's ``PipelineSetting.env_var``.
3. The dataclass default.

Example::

    from dataclasses import dataclass, field
    from doc_chipper.core.settings_schema import PipelineSetting, SettingType

    class MyParser(BaseParser):
        @dataclass
        class Settings:
            api_key: str = field(
                default="",
                metadata={"pipeline_setting": PipelineSetting(
                    setting_type=SettingType.SECRET,
                    required=True,
                    description="API key",
                    env_var="MY_PARSER_API_KEY",
                )},
            )

OpenContracts resolved the same schema from its ``PipelineSettings`` database
singleton; Doc Chipper has no database, so the environment is the only ambient
configuration source.
"""

from __future__ import annotations

import dataclasses
import logging
import os
from abc import ABC
from collections.abc import Mapping
from copy import deepcopy
from typing import Any, ClassVar, Optional

logger = logging.getLogger(__name__)


class PipelineComponentBase(ABC):
    """Settings-aware base for parsers, converters, enrichers and thumbnailers."""

    # Subclasses override this with their Settings dataclass.
    Settings: ClassVar[Optional[type[Any]]] = None

    title: str = ""
    description: str = ""
    author: str = ""
    dependencies: ClassVar[list[str]] = []
    # JSON schema describing call-time inputs a user may supply.
    input_schema: ClassVar[Mapping] = {}

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        # Imported here to avoid a circular import.
        from doc_chipper.core.settings_schema import hide_secret_settings_from_repr

        hide_secret_settings_from_repr(cls.__dict__.get("Settings"))

    def __init__(
        self,
        *,
        component_settings: Optional[Mapping[str, Any]] = None,
        environ: Optional[Mapping[str, str]] = None,
        **kwargs: Any,
    ):
        """
        Args:
            component_settings: Explicit settings overriding environment values.
            environ: Environment mapping to read ``env_var`` values from.
                Defaults to ``os.environ``; tests pass a dict for isolation.
        """
        super().__init__()
        self._full_class_path = f"{self.__class__.__module__}.{self.__class__.__name__}"
        self._explicit_settings: dict[str, Any] = deepcopy(dict(component_settings or {}))
        self._environ: Mapping[str, str] = os.environ if environ is None else environ
        self._component_settings_cache: Optional[dict[str, Any]] = None
        self._settings: Optional[Any] = self._load_settings(strict=False)
        # Coded observations for this run (see report()). The pipeline builds
        # a fresh instance per run, so instance state is per document.
        self.diagnostics: list[Any] = []

    def report(self, code: str, detail: str, page: Optional[int] = None) -> None:
        """Record a coded diagnostic about the current document.

        ``code`` is a :data:`doc_chipper.extraction.DiagnosticCode` (e.g.
        ``"ocr_low_confidence"``). The pipeline collects these into
        ``Extraction.diagnostics`` after the component's stage, tagged with
        the component's name. Safe to call from worker threads.
        """
        from doc_chipper.extraction import DIAGNOSTIC_CODES, Diagnostic

        if code not in DIAGNOSTIC_CODES:
            logger.warning("%s reported unknown diagnostic code %r", self._full_class_path, code)
        self.diagnostics.append(Diagnostic(code=code, detail=detail, page=page))  # type: ignore[arg-type]

    @classmethod
    def class_path(cls) -> str:
        return f"{cls.__module__}.{cls.__name__}"

    @property
    def settings(self) -> Optional[Any]:
        """The validated Settings dataclass instance, or None without a schema."""
        return self._settings

    def _load_settings(self, strict: bool = False) -> Optional[Any]:
        if self.Settings is None or not dataclasses.is_dataclass(self.Settings):
            return None

        from doc_chipper.core.settings_schema import (
            ConfigurationError,
            create_settings_instance,
        )

        settings_dict = self.get_component_settings()
        try:
            return create_settings_instance(self.__class__, settings_dict, strict=strict)
        except ConfigurationError:
            if strict:
                raise
            logger.warning(
                "Component '%s' has missing required settings. Using defaults where available.",
                self._full_class_path,
            )
            return create_settings_instance(self.__class__, settings_dict, strict=False)

    def reload_settings(self, strict: bool = False) -> Optional[Any]:
        """Re-resolve settings (e.g. after the environment changed)."""
        self._component_settings_cache = None
        self._settings = self._load_settings(strict=strict)
        return self._settings

    def validate_settings(self) -> tuple[bool, list[str]]:
        """Validate this component's current settings."""
        if self.Settings is None:
            return True, []
        from doc_chipper.core.settings_schema import validate_settings

        return validate_settings(self.__class__, self.get_component_settings())

    @classmethod
    def get_settings_schema(cls) -> dict[str, dict[str, Any]]:
        """The settings schema for this component class (empty without one)."""
        from doc_chipper.core.settings_schema import (
            get_settings_schema as extract_schema,
        )

        return extract_schema(cls)

    def get_component_settings(self) -> dict[str, Any]:
        """Resolved settings as a plain dict (a defensive deep copy).

        Explicit values win; env vars fill only fields without an explicit
        value (empty env vars count as unset; set ones are coerced to the
        field's type); fields with neither are left out so the dataclass
        default applies. Explicit keys outside the schema pass through unchanged so
        schema-less components can still receive configuration.
        """
        if self._component_settings_cache is None:
            from doc_chipper.core.settings_schema import _coerce_value

            resolved: dict[str, Any] = {}
            for name, info in self.get_settings_schema().items():
                env_var = info.get("env_var")
                if not env_var:
                    continue
                raw = self._environ.get(env_var)
                # An empty env var (``FOO=`` in a compose file) means "not
                # set": leave the field out so the dataclass default applies.
                if raw is None or raw == "":
                    continue
                # Env values are always strings; coerce them to the field's
                # type so call-time kwargs (merge_kwargs) and validators see
                # e.g. ``False`` rather than the truthy string ``"false"``.
                resolved[name] = _coerce_value(raw, info.get("python_type", ""))
            resolved.update(self._explicit_settings)
            self._component_settings_cache = resolved
        return deepcopy(self._component_settings_cache)

    def describe(self) -> dict[str, Any]:
        """Serializable metadata for discovery endpoints."""
        return {
            "class_path": self._full_class_path,
            "title": self.title,
            "description": self.description,
            "author": self.author,
        }
