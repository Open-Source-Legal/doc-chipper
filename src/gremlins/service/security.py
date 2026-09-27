"""Access keys, submission auth, per-job settings policy and SSRF guards."""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import secrets
import socket
import uuid
from typing import Any, Optional
from urllib.parse import urlsplit

from gremlins.core.settings_schema import SettingType
from gremlins.registry import ComponentKind, get_component_class

ACCESS_KEY_BYTES = 32
# Setting names matching these redirect a component's network traffic, so the
# "safe" per-job policy refuses them (a client could otherwise point a parser
# at an internal host).
_NETWORK_SETTING_MARKERS = ("url", "host", "endpoint", "base_uri", "address")


def new_job_id() -> str:
    return uuid.uuid4().hex


def new_access_key() -> str:
    return secrets.token_urlsafe(ACCESS_KEY_BYTES)


def hash_access_key(access_key: str) -> str:
    return hashlib.sha256(access_key.encode("utf-8")).hexdigest()


def access_key_matches(access_key: Optional[str], stored_hash: str) -> bool:
    """Constant-time comparison of a presented key against the stored hash."""
    if not access_key:
        return False
    return hmac.compare_digest(hash_access_key(access_key), stored_hash)


def api_key_valid(presented: Optional[str], configured: list[str]) -> bool:
    """Whether ``presented`` is one of the configured submission keys."""
    if not configured:
        return True
    if not presented:
        return False
    # Compare against every key so timing does not reveal which one matched.
    matched = False
    for key in configured:
        matched |= hmac.compare_digest(presented.encode(), key.encode())
    return matched


class JobSettingsRejected(ValueError):
    """A per-job settings override violates the configured policy."""


def check_job_settings(
    settings: dict[str, dict[str, Any]], policy: str, kinds: dict[str, ComponentKind]
) -> None:
    """Validate per-job component settings against ``policy``.

    Args:
        settings: ``{component_name: {setting: value}}`` from the request.
        policy: ``"none"``, ``"safe"`` or ``"all"``.
        kinds: Which component kind each named component is.

    Raises:
        JobSettingsRejected: On any violation.
    """
    if not settings:
        return
    if policy == "none":
        raise JobSettingsRejected("Per-job component settings are disabled on this service")
    for component, values in settings.items():
        if component not in kinds:
            raise JobSettingsRejected(
                f"Settings given for '{component}', which this job does not use"
            )
        if not isinstance(values, dict):
            raise JobSettingsRejected(f"Settings for '{component}' must be an object")
        if policy == "all":
            continue
        cls = get_component_class(kinds[component], component, allow_class_paths=False)
        schema = cls.get_settings_schema()
        for name in values:
            info = schema.get(name)
            if info is None:
                raise JobSettingsRejected(f"'{component}' has no setting '{name}'")
            if info.get("type") == SettingType.SECRET.value:
                raise JobSettingsRejected(f"'{component}.{name}' is a secret setting")
            lowered = name.lower()
            if any(marker in lowered for marker in _NETWORK_SETTING_MARKERS):
                raise JobSettingsRejected(
                    f"'{component}.{name}' changes where the service connects"
                )


class UnsafeCallbackURL(ValueError):
    """A webhook URL targets a disallowed scheme or address."""


def check_callback_url(url: str, allow_private: bool) -> None:
    """Reject non-HTTP(S) URLs and, unless allowed, internal addresses.

    Every address the host resolves to is checked, so a DNS name pointing at
    a private or metadata address is refused. The worker re-checks at delivery
    time to narrow DNS-rebinding windows.
    """
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise UnsafeCallbackURL("callback_url must be an absolute http(s) URL")
    if parts.username or parts.password:
        raise UnsafeCallbackURL("callback_url must not embed credentials")
    if allow_private:
        return
    try:
        infos = socket.getaddrinfo(parts.hostname, parts.port or None, type=socket.SOCK_STREAM)
    except socket.gaierror as e:
        raise UnsafeCallbackURL(f"callback_url host does not resolve: {e}") from e
    for info in infos:
        address = ipaddress.ip_address(info[4][0])
        if not address.is_global:
            raise UnsafeCallbackURL("callback_url resolves to a non-public address")


def sign_payload(secret: str, timestamp: str, body: bytes) -> str:
    """``sha256=<hex>`` HMAC over ``"<timestamp>.<body>"``."""
    digest = hmac.new(
        secret.encode("utf-8"), timestamp.encode("utf-8") + b"." + body, hashlib.sha256
    ).hexdigest()
    return f"sha256={digest}"
