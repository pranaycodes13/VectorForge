import hmac
import re
import uuid
from dataclasses import FrozenInstanceError

import pytest

from app.core.exceptions import AuthenticationError
from app.security import (
    AuthenticatedTenant,
    IssuedApiKey,
    ParsedApiKey,
    generate_api_key,
    hash_api_secret,
    parse_api_key,
    verify_api_secret,
)


def test_generate_api_key_format_entropy_and_safe_repr():
    first = generate_api_key()
    second = generate_api_key()

    assert isinstance(first, IssuedApiKey)
    assert first.full_key.startswith("vf_")
    assert first.full_key.count(".") == 1
    assert first.full_key == f"vf_{first.public_id}.{first.secret}"

    assert re.fullmatch(r"[0-9a-f]{32}", first.public_id)
    assert re.fullmatch(r"[A-Za-z0-9_-]+", first.secret)
    # 32 random bytes urlsafe base64 encodes to 43 chars (>= 256 bits).
    assert len(first.secret) >= 43
    assert re.fullmatch(r"[0-9a-f]{64}", first.key_hash)
    assert first.key_hash == hash_api_secret(first.secret)

    assert first.public_id != second.public_id
    assert first.secret != second.secret
    assert first.full_key != second.full_key

    key_repr = repr(first)
    assert first.public_id in key_repr
    assert first.key_hash in key_repr
    assert first.secret not in key_repr
    assert first.full_key not in key_repr


def test_parse_api_key_accepts_valid_key_and_hides_secret_in_repr():
    issued = generate_api_key()
    parsed = parse_api_key(issued.full_key)

    assert isinstance(parsed, ParsedApiKey)
    assert parsed.public_id == issued.public_id
    assert parsed.secret == issued.secret
    assert issued.secret not in repr(parsed)
    assert issued.public_id in repr(parsed)


@pytest.mark.parametrize(
    "bad_key",
    [
        "",
        "   ",
        None,
        123,
        f"sk_{'a' * 32}.validsecret",
        f"VF_{'a' * 32}.validsecret",
        f"vf_{'a' * 31}.validsecret",
        f"vf_{'a' * 33}.validsecret",
        f"vf_{'A' * 32}.validsecret",
        f"vf_{'g' * 32}.validsecret",
        f"vf_{'a' * 32}validsecret",
        f"vf_{'a' * 32}.part1.part2",
        f"vf_{'a' * 32}.",
        f"vf_{'a' * 32}.bad+secret=",
        f"vf_{'a' * 32}.bad secret",
        f" vf_{'a' * 32}.validsecret",
        f"vf_{'a' * 32}.validsecret ",
    ],
)
def test_parse_api_key_rejects_malformed_inputs_without_leaking(bad_key):
    with pytest.raises(AuthenticationError) as exc_info:
        parse_api_key(bad_key)  # type: ignore[arg-type]

    msg = str(exc_info.value)
    assert msg == "Invalid API key"
    if isinstance(bad_key, str) and bad_key.strip():
        assert bad_key not in msg


def test_hash_api_secret_deterministic_and_validates_input():
    digest_1 = hash_api_secret("my-secret-token")
    digest_2 = hash_api_secret("my-secret-token")

    assert digest_1 == digest_2
    assert re.fullmatch(r"[0-9a-f]{64}", digest_1)

    for bad_secret in ("", "   ", None, 123):
        with pytest.raises(ValueError):
            hash_api_secret(bad_secret)  # type: ignore[arg-type]


def test_verify_api_secret_uses_constant_time_compare_digest(monkeypatch):
    issued = generate_api_key()
    calls: list[tuple[str, str]] = []
    orig_compare = hmac.compare_digest

    def tracked_compare(a, b):
        calls.append((a, b))
        return orig_compare(a, b)

    monkeypatch.setattr(hmac, "compare_digest", tracked_compare)

    assert verify_api_secret(issued.secret, issued.key_hash) is True
    assert verify_api_secret("wrong-secret", issued.key_hash) is False
    assert verify_api_secret("", issued.key_hash) is False
    assert verify_api_secret(None, issued.key_hash) is False  # type: ignore[arg-type]
    assert len(calls) == 2

    for bad_hash in ("short", "A" * 64, "z" * 64, None, 123):
        with pytest.raises(ValueError):
            verify_api_secret(issued.secret, bad_hash)  # type: ignore[arg-type]


def test_authenticated_tenant_is_immutable_and_has_no_secret():
    tenant = AuthenticatedTenant(
        tenant_id=uuid.uuid4(),
        tenant_name="workspace",
        api_key_id=uuid.uuid4(),
    )

    with pytest.raises(FrozenInstanceError):
        tenant.tenant_name = "mutated"  # type: ignore[misc]

    assert not hasattr(tenant, "secret")
    assert not hasattr(tenant, "key_hash")
    assert not hasattr(tenant, "full_key")
