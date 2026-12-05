"""Service configuration, read from ``DOC_CHIPPER_*`` environment variables."""

from __future__ import annotations

import json
from functools import lru_cache
from typing import Annotated, Any, Optional

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from doc_chipper.constants import DEFAULT_PARSERS, DEFAULT_THUMBNAILERS

MEGABYTE = 1024 * 1024
DAY_SECONDS = 24 * 60 * 60


class ServiceSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="DOC_CHIPPER_", env_file=None)

    # --- State backend ---------------------------------------------------------
    # Redis URL for job state, queue and blobs. Required for any deployment
    # with more than one process; ``memory://`` is a single-process dev/test
    # backend that loses everything on restart.
    redis_url: str = "memory://"
    key_prefix: str = "doc-chipper"

    # --- Limits -----------------------------------------------------------------
    max_upload_bytes: int = 100 * MEGABYTE
    job_ttl_seconds: int = DAY_SECONDS
    max_attempts: int = 3
    retry_backoff_seconds: float = 5.0

    # --- Worker -----------------------------------------------------------------
    worker_concurrency: int = 2
    lease_seconds: int = 60
    poll_interval_seconds: float = 1.0
    sse_poll_interval_seconds: float = 0.5
    sse_keepalive_seconds: float = 15.0

    # --- Access control ---------------------------------------------------------
    # Submission keys (clients send ``Authorization: Bearer <key>``). Empty
    # means anyone who can reach the service may submit jobs.
    api_keys: Annotated[list[str], NoDecode] = Field(default_factory=list)
    # Per-job component settings: "safe" allows only non-secret settings that
    # do not redirect network traffic (no *_url / host / endpoint fields);
    # "all" allows any setting; "none" rejects per-job settings.
    job_settings_policy: str = "safe"
    # Components clients may name; empty means every registered component.
    allowed_parsers: Annotated[list[str], NoDecode] = Field(default_factory=list)
    allowed_enrichers: Annotated[list[str], NoDecode] = Field(default_factory=list)

    # --- Routing ----------------------------------------------------------------
    default_parsers: dict[str, str] = Field(default_factory=lambda: dict(DEFAULT_PARSERS))
    default_thumbnailers: dict[str, str] = Field(default_factory=lambda: dict(DEFAULT_THUMBNAILERS))
    # Converter applied to formats no parser supports (e.g. "gotenberg").
    default_converter: Optional[str] = None

    # --- Webhooks ----------------------------------------------------------------
    webhooks_enabled: bool = True
    # HMAC-SHA256 key for ``X-Doc-Chipper-Signature``. Webhooks are unsigned
    # when unset.
    webhook_secret: Optional[str] = None
    webhook_timeout_seconds: float = 10.0
    # Permit callbacks to loopback/private addresses (local development only).
    webhook_allow_private_hosts: bool = False

    @field_validator("api_keys", "allowed_parsers", "allowed_enrichers", mode="before")
    @classmethod
    def _split_csv(cls, value: Any) -> Any:
        if isinstance(value, str):
            stripped = value.strip()
            if stripped.startswith("["):
                return json.loads(stripped)
            return [part.strip() for part in stripped.split(",") if part.strip()]
        return value

    @field_validator("default_converter", "webhook_secret", mode="before")
    @classmethod
    def _blank_is_none(cls, value: Any) -> Any:
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator("job_settings_policy")
    @classmethod
    def _check_policy(cls, value: str) -> str:
        if value not in ("safe", "all", "none"):
            raise ValueError("job_settings_policy must be one of: safe, all, none")
        return value

    @property
    def uses_memory_backend(self) -> bool:
        return self.redis_url.startswith("memory://")


@lru_cache(maxsize=1)
def get_settings() -> ServiceSettings:
    return ServiceSettings()
