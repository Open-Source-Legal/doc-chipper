"""Access keys, submission auth, per-job settings policy and SSRF guards."""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import secrets
import socket
import uuid
from typing import Optional
from urllib.parse import urlsplit

from doc_chipper.policy import SettingsRejected, check_settings

ACCESS_KEY_BYTES = 32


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


# The per-request settings policy lives in core so the extractor enforces the
# same rules; these names are kept for existing imports.
JobSettingsRejected = SettingsRejected
check_job_settings = check_settings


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
