"""Tests for PipelineComponentBase settings resolution.

Ported from OpenContracts' ``test_pipeline_component_base.py``. OC resolved
settings from the ``PipelineSettings`` DB singleton; Doc Chipper resolves them
per field from explicit ``component_settings`` > ``env_var`` (read from the
``environ`` mapping) > dataclass default. Every test passes an explicit
``environ`` dict so ambient environment variables cannot leak in.
"""

from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from unittest.mock import patch

import pytest

from doc_chipper.core.base_component import PipelineComponentBase
from doc_chipper.core.settings_schema import (
    ConfigurationError,
    PipelineSetting,
    SettingType,
)


class DummyComponent(PipelineComponentBase):
    """A simple component for testing settings loading (no Settings dataclass)."""


class DummyComponentWithSettings(PipelineComponentBase):
    """A component with a Settings dataclass for testing schema-based loading."""

    title = "Dummy"
    description = "A dummy component"
    author = "Tests"

    @dataclass
    class Settings:
        api_key: str = field(
            default="",
            metadata={
                "pipeline_setting": PipelineSetting(
                    setting_type=SettingType.SECRET,
                    required=True,
                    description="API key for testing",
                    env_var="DUMMY_API_KEY",
                )
            },
        )
        service_url: str = field(
            default="",
            metadata={
                "pipeline_setting": PipelineSetting(
                    setting_type=SettingType.REQUIRED,
                    required=True,
                    description="Service URL",
                    env_var="DUMMY_SERVICE_URL",
                )
            },
        )
        timeout: int = field(
            default=30,
            metadata={
                "pipeline_setting": PipelineSetting(
                    setting_type=SettingType.OPTIONAL,
                    description="Request timeout in seconds",
                    env_var="DUMMY_TIMEOUT",
                )
            },
        )
        debug: bool = field(
            default=False,
            metadata={
                "pipeline_setting": PipelineSetting(
                    setting_type=SettingType.OPTIONAL,
                    description="Enable debug mode",
                    env_var="DUMMY_DEBUG",
                )
            },
        )
        port: int = field(
            default=8080,
            metadata={
                "pipeline_setting": PipelineSetting(
                    setting_type=SettingType.OPTIONAL,
                    description="Port",
                    env_var="DUMMY_PORT",
                    validation=lambda x: 1 <= x <= 65535,
                )
            },
        )


class CountingEnviron(Mapping):
    """A read-only environ mapping that counts lookups."""

    def __init__(self, data: dict[str, str]):
        self.data = data
        self.lookups = 0

    def __getitem__(self, key: str) -> str:
        self.lookups += 1
        return self.data[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self.data)

    def __len__(self) -> int:
        return len(self.data)


# ---------------------------------------------------------------------------
# Ported: schema-less components (OC TestPipelineComponentBaseSettings)
# ---------------------------------------------------------------------------


class TestSchemaLessComponent:
    def test_load_explicit_settings(self):
        """Explicit settings are returned (OC: loaded from DB by class path)."""
        expected = {"api_key": "test-key", "timeout": 30}
        component = DummyComponent(component_settings=expected, environ={})
        result = component.get_component_settings()
        assert result["api_key"] == "test-key"
        assert result["timeout"] == 30

    def test_no_settings_returns_empty(self):
        """No explicit settings and no schema -> empty dict."""
        assert DummyComponent(environ={}).get_component_settings() == {}

    def test_empty_component_settings_returns_empty(self):
        assert DummyComponent(component_settings={}, environ={}).get_component_settings() == {}

    def test_environment_ignored_without_schema(self):
        """Without a schema there are no env_var names, so env is never read."""
        component = DummyComponent(environ={"api_key": "x", "DUMMY_API_KEY": "y"})
        assert component.get_component_settings() == {}

    def test_settings_snapshot_until_reload(self):
        """Resolved settings stay cached until an explicit reload."""
        component = DummyComponent(component_settings={"found": True}, environ={})
        assert component.get_component_settings() == {"found": True}
        # Mutating the private explicit dict simulates a config change that
        # the cached snapshot must not see until reload.
        component._explicit_settings = {}
        assert component.get_component_settings() == {"found": True}
        component.reload_settings()
        assert component.get_component_settings() == {}

    def test_environ_read_once_per_instance(self):
        """Repeated calls reuse one resolution (OC: one DB fetch)."""
        env = CountingEnviron({"DUMMY_TIMEOUT": "45"})
        component = DummyComponentWithSettings(environ=env)
        lookups_after_init = env.lookups
        assert component.get_component_settings()["timeout"] == 45
        assert component.get_component_settings()["timeout"] == 45
        assert env.lookups == lookups_after_init

    def test_returned_settings_cannot_mutate_cached_snapshot(self):
        """Top-level and nested caller mutations do not poison the cache."""
        component = DummyComponent(
            component_settings={"timeout": 30, "nested": {"values": [1, 2]}},
            environ={},
        )
        first = component.get_component_settings()
        first["timeout"] = 999
        first["nested"]["values"].append(3)
        assert component.get_component_settings() == {
            "timeout": 30,
            "nested": {"values": [1, 2]},
        }

    def test_caller_dict_mutation_after_construction_has_no_effect(self):
        """The constructor deep-copies ``component_settings``."""
        passed = {"timeout": 30, "nested": {"values": [1]}}
        component = DummyComponent(component_settings=passed, environ={})
        passed["timeout"] = 1
        passed["nested"]["values"].append(2)
        component.reload_settings()
        assert component.get_component_settings() == {
            "timeout": 30,
            "nested": {"values": [1]},
        }


# ---------------------------------------------------------------------------
# Ported: components with a Settings dataclass
# ---------------------------------------------------------------------------


class TestComponentWithSettingsDataclass:
    def test_settings_property_returns_dataclass_instance(self):
        component = DummyComponentWithSettings(
            component_settings={"timeout": 60, "debug": True}, environ={}
        )
        assert component.settings is not None
        assert isinstance(component.settings, DummyComponentWithSettings.Settings)
        assert component.settings.timeout == 60
        assert component.settings.debug is True

    def test_settings_property_none_without_dataclass(self):
        assert DummyComponent(environ={}).settings is None

    def test_settings_none_when_settings_is_not_a_dataclass(self):
        """A non-dataclass ``Settings`` attribute yields no settings instance."""

        class NotADataclass(PipelineComponentBase):
            class Settings:
                timeout = 5

        component = NotADataclass(environ={})
        assert component.settings is None
        assert component.get_settings_schema() == {}

    def test_settings_defaults_when_nothing_configured(self):
        component = DummyComponentWithSettings(environ={})
        assert component.settings is not None
        assert component.settings.api_key == ""
        assert component.settings.timeout == 30
        assert component.settings.debug is False

    def test_reload_settings_refreshes(self):
        """reload_settings() picks up a changed environ mapping."""
        env: dict[str, str] = {}
        component = DummyComponentWithSettings(environ=env)
        assert component.settings.timeout == 30

        env["DUMMY_TIMEOUT"] = "120"
        # Still the cached snapshot until reload.
        assert component.settings.timeout == 30
        assert "timeout" not in component.get_component_settings()

        result = component.reload_settings()
        assert result is component.settings
        assert component.settings.timeout == 120
        assert component.get_component_settings()["timeout"] == 120

    def test_validate_settings_reports_missing_required(self):
        """Missing non-secret required fields are reported; SECRET fields are skipped."""
        component = DummyComponentWithSettings(environ={})
        is_valid, errors = component.validate_settings()
        assert not is_valid
        assert any("service_url" in e for e in errors)
        assert not any("api_key" in e for e in errors)

    def test_validate_settings_passes_when_configured(self):
        component = DummyComponentWithSettings(
            component_settings={"api_key": "test-key-123", "service_url": "http://localhost"},
            environ={},
        )
        assert component.validate_settings() == (True, [])

    def test_validate_settings_true_without_schema(self):
        assert DummyComponent(environ={}).validate_settings() == (True, [])

    def test_get_settings_schema_returns_schema(self):
        schema = DummyComponentWithSettings.get_settings_schema()
        assert {"api_key", "timeout", "debug"} <= set(schema)
        assert schema["api_key"]["type"] == "secret"
        assert schema["api_key"]["required"] is True
        assert schema["api_key"]["env_var"] == "DUMMY_API_KEY"

    def test_get_settings_schema_empty_without_dataclass(self):
        assert DummyComponent.get_settings_schema() == {}


# ---------------------------------------------------------------------------
# Ported: error paths in _load_settings
# ---------------------------------------------------------------------------


class TestLoadSettingsErrorPaths:
    def test_reload_settings_strict_raises_configuration_error(self):
        """reload_settings(strict=True) raises for a missing non-secret required field."""
        component = DummyComponentWithSettings(environ={})
        with pytest.raises(ConfigurationError) as exc_info:
            component.reload_settings(strict=True)
        assert "service_url" in exc_info.value.missing_settings

    def test_load_settings_strict_raises_configuration_error(self):
        component = DummyComponentWithSettings(environ={})
        with pytest.raises(ConfigurationError):
            component._load_settings(strict=True)

    def test_strict_passes_when_required_supplied_via_env(self):
        component = DummyComponentWithSettings(environ={"DUMMY_SERVICE_URL": "http://svc"})
        settings = component.reload_settings(strict=True)
        assert settings.service_url == "http://svc"

    def test_strict_does_not_require_secret(self):
        """SECRET fields are enforced by the component at call time, not strict loading."""
        component = DummyComponentWithSettings(
            component_settings={"service_url": "http://svc"}, environ={}
        )
        assert component.reload_settings(strict=True).api_key == ""

    def test_constructor_is_non_strict(self):
        """Missing required settings never raise at construction time."""
        component = DummyComponentWithSettings(environ={})
        assert component.settings is not None
        assert component.settings.service_url == ""

    def test_load_settings_non_strict_fallback_on_configuration_error(self):
        """Non-strict _load_settings logs and retries when ConfigurationError is raised."""
        component = DummyComponentWithSettings(environ={})
        fallback_instance = DummyComponentWithSettings.Settings(
            api_key="", service_url="", timeout=30, debug=False
        )
        with patch("doc_chipper.core.settings_schema.create_settings_instance") as mock_create:
            mock_create.side_effect = [
                ConfigurationError("test.path", ["api_key"]),
                fallback_instance,
            ]
            result = component._load_settings(strict=False)
        assert result is fallback_instance
        assert mock_create.call_count == 2
        _, kwargs = mock_create.call_args
        assert kwargs.get("strict", True) is False

    def test_value_error_propagates(self):
        """Unlike OC, ValueError from create_settings_instance is not swallowed."""
        component = DummyComponentWithSettings(environ={})
        with patch(
            "doc_chipper.core.settings_schema.create_settings_instance",
            side_effect=ValueError("No Settings dataclass"),
        ):
            with pytest.raises(ValueError):
                component._load_settings(strict=False)


# ---------------------------------------------------------------------------
# New: Doc Chipper env-var resolution
# ---------------------------------------------------------------------------


class TestEnvResolution:
    def test_env_fills_field(self):
        component = DummyComponentWithSettings(environ={"DUMMY_API_KEY": "from-env"})
        assert component.get_component_settings() == {"api_key": "from-env"}
        assert component.settings.api_key == "from-env"

    def test_precedence_explicit_over_env_over_default(self):
        component = DummyComponentWithSettings(
            component_settings={"timeout": 5},
            environ={"DUMMY_TIMEOUT": "99", "DUMMY_API_KEY": "env-key"},
        )
        assert component.settings.timeout == 5  # explicit beats env
        assert component.settings.api_key == "env-key"  # env beats default
        assert component.settings.debug is False  # default

    def test_falsy_explicit_value_still_wins_over_env(self):
        """Explicit values win even when falsy (0, False, "")."""
        component = DummyComponentWithSettings(
            component_settings={"timeout": 0, "debug": False, "api_key": ""},
            environ={"DUMMY_TIMEOUT": "99", "DUMMY_DEBUG": "true", "DUMMY_API_KEY": "k"},
        )
        resolved = component.get_component_settings()
        assert resolved["timeout"] == 0
        assert resolved["debug"] is False
        assert resolved["api_key"] == ""
        assert component.settings.timeout == 0
        assert component.settings.debug is False

    def test_empty_env_var_is_unset(self):
        """``FOO=`` falls back to the dataclass default rather than ``""``."""
        component = DummyComponentWithSettings(environ={"DUMMY_TIMEOUT": "", "DUMMY_API_KEY": ""})
        assert component.get_component_settings() == {}
        assert component.settings.timeout == 30

    def test_env_values_are_coerced_in_resolved_dict(self):
        """Env strings are coerced so kwargs see real bools/ints, not "false"."""
        component = DummyComponentWithSettings(
            environ={"DUMMY_DEBUG": "false", "DUMMY_TIMEOUT": "45"}
        )
        resolved = component.get_component_settings()
        assert resolved["debug"] is False
        assert resolved["timeout"] == 45

    def test_env_value_passes_typed_validator(self):
        """A validator comparing ints works on an env-sourced value."""
        component = DummyComponentWithSettings(
            component_settings={"service_url": "http://svc"},
            environ={"DUMMY_PORT": "8081"},
        )
        assert component.validate_settings() == (True, [])
        bad = DummyComponentWithSettings(
            component_settings={"service_url": "http://svc"},
            environ={"DUMMY_PORT": "70000"},
        )
        is_valid, errors = bad.validate_settings()
        assert not is_valid
        assert any("port" in e for e in errors)

    def test_environ_isolation(self, monkeypatch):
        """An explicit ``environ`` mapping shadows ``os.environ`` entirely."""
        monkeypatch.setenv("DUMMY_API_KEY", "from-os-environ")
        component = DummyComponentWithSettings(environ={})
        assert component.settings.api_key == ""

    def test_defaults_to_os_environ(self, monkeypatch):
        monkeypatch.setenv("DUMMY_API_KEY", "from-os-environ")
        component = DummyComponentWithSettings()
        assert component.settings.api_key == "from-os-environ"

    def test_reload_sees_os_environ_changes(self, monkeypatch):
        monkeypatch.delenv("DUMMY_TIMEOUT", raising=False)
        component = DummyComponentWithSettings()
        assert component.settings.timeout == 30
        monkeypatch.setenv("DUMMY_TIMEOUT", "77")
        component.reload_settings()
        assert component.settings.timeout == 77

    def test_explicit_keys_outside_schema_pass_through(self):
        component = DummyComponentWithSettings(component_settings={"extra": {"a": 1}}, environ={})
        assert component.get_component_settings() == {"extra": {"a": 1}}
        assert not hasattr(component.settings, "extra")

    def test_non_env_fields_not_read_from_env(self):
        """Only fields declaring ``env_var`` consult the environment."""
        component = DummyComponentWithSettings(environ={"timeout": "1", "TIMEOUT": "2"})
        assert component.settings.timeout == 30


# ---------------------------------------------------------------------------
# New: metadata helpers
# ---------------------------------------------------------------------------


class TestMetadata:
    def test_class_path(self):
        assert DummyComponentWithSettings.class_path() == (f"{__name__}.DummyComponentWithSettings")

    def test_describe(self):
        component = DummyComponentWithSettings(environ={})
        assert component.describe() == {
            "class_path": f"{__name__}.DummyComponentWithSettings",
            "title": "Dummy",
            "description": "A dummy component",
            "author": "Tests",
        }

    def test_describe_matches_class_path(self):
        component = DummyComponent(environ={})
        assert component.describe()["class_path"] == DummyComponent.class_path()
