import pytest
from pydantic import ValidationError

from doc_chipper.service.config import ServiceSettings


def test_defaults_are_single_process_dev():
    settings = ServiceSettings()
    assert settings.uses_memory_backend
    assert settings.api_keys == []
    assert settings.default_parsers["pdf"] == "docling"
    assert settings.default_converter is None


@pytest.mark.parametrize(
    "raw, expected",
    [("k1", ["k1"]), ("k1, k2 ,", ["k1", "k2"]), ('["a","b"]', ["a", "b"]), ("", [])],
)
def test_list_fields_from_env(monkeypatch, raw, expected):
    monkeypatch.setenv("DOC_CHIPPER_API_KEYS", raw)
    monkeypatch.setenv("DOC_CHIPPER_ALLOWED_PARSERS", raw)
    settings = ServiceSettings()
    assert settings.api_keys == expected
    assert settings.allowed_parsers == expected


def test_blank_optional_strings_are_unset(monkeypatch):
    monkeypatch.setenv("DOC_CHIPPER_DEFAULT_CONVERTER", "")
    monkeypatch.setenv("DOC_CHIPPER_WEBHOOK_SECRET", "  ")
    settings = ServiceSettings()
    assert settings.default_converter is None
    assert settings.webhook_secret is None


def test_routing_table_from_env_json(monkeypatch):
    monkeypatch.setenv("DOC_CHIPPER_DEFAULT_PARSERS", '{"pdf": "warp_ingest"}')
    monkeypatch.setenv("DOC_CHIPPER_REDIS_URL", "redis://redis:6379/0")
    settings = ServiceSettings()
    assert settings.default_parsers == {"pdf": "warp_ingest"}
    assert not settings.uses_memory_backend


def test_invalid_policy_rejected(monkeypatch):
    monkeypatch.setenv("DOC_CHIPPER_JOB_SETTINGS_POLICY", "yolo")
    with pytest.raises(ValidationError):
        ServiceSettings()
