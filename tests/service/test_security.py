import hashlib
import hmac

import pytest

from doc_chipper.registry import ComponentKind
from doc_chipper.service.security import (
    JobSettingsRejected,
    UnsafeCallbackURL,
    access_key_matches,
    api_key_valid,
    check_callback_url,
    check_job_settings,
    hash_access_key,
    new_access_key,
    new_job_id,
    sign_payload,
)


def test_access_keys_are_random_and_hashed():
    a, b = new_access_key(), new_access_key()
    assert a != b and len(a) >= 40
    assert hash_access_key(a) != a
    assert access_key_matches(a, hash_access_key(a))
    assert not access_key_matches(b, hash_access_key(a))
    assert not access_key_matches(None, hash_access_key(a))
    assert not access_key_matches("", hash_access_key(a))


def test_job_ids_are_unique_hex():
    ids = {new_job_id() for _ in range(100)}
    assert len(ids) == 100
    assert all(len(i) == 32 and int(i, 16) >= 0 for i in ids)


def test_api_key_valid():
    assert api_key_valid(None, [])
    assert api_key_valid("k2", ["k1", "k2"])
    assert not api_key_valid("nope", ["k1"])
    assert not api_key_valid(None, ["k1"])


KINDS = {"docling": ComponentKind.PARSER, "llamaparse": ComponentKind.PARSER}


def test_job_settings_safe_policy_allows_plain_settings():
    check_job_settings({"docling": {"force_ocr": True}}, "safe", KINDS)


@pytest.mark.parametrize(
    "settings, match",
    [
        ({"docling": {"service_url": "http://169.254.169.254"}}, "connects"),
        ({"llamaparse": {"api_key": "x"}}, "secret"),
        ({"docling": {"not_a_setting": 1}}, "no setting"),
        ({"text": {"chunkers": []}}, "does not use"),
        ({"docling": "force_ocr"}, "object"),
    ],
)
def test_job_settings_safe_policy_rejections(settings, match):
    with pytest.raises(JobSettingsRejected, match=match):
        check_job_settings(settings, "safe", KINDS)


def test_job_settings_policies():
    check_job_settings({"docling": {"service_url": "http://x"}}, "all", KINDS)
    check_job_settings({}, "none", KINDS)
    with pytest.raises(JobSettingsRejected, match="disabled"):
        check_job_settings({"docling": {"force_ocr": True}}, "none", KINDS)


@pytest.mark.parametrize(
    "url",
    [
        "ftp://example.com/hook",
        "not a url",
        "http://user:pass@example.com/hook",
        "http://127.0.0.1/hook",
        "http://169.254.169.254/latest/meta-data",
        "http://10.0.0.5/hook",
        "http://[::1]/hook",
        "http://localhost/hook",
    ],
)
def test_callback_url_rejections(url):
    with pytest.raises(UnsafeCallbackURL):
        check_callback_url(url, allow_private=False)


def test_callback_url_private_allowed_when_configured():
    check_callback_url("http://127.0.0.1:9000/hook", allow_private=True)


def test_callback_url_public_ip_literal_allowed():
    check_callback_url("https://93.184.215.14/hook", allow_private=False)


def test_sign_payload_is_hmac_over_timestamp_and_body():
    expected = hmac.new(b"s3cret", b"123.{}", hashlib.sha256).hexdigest()
    assert sign_payload("s3cret", "123", b"{}") == f"sha256={expected}"
