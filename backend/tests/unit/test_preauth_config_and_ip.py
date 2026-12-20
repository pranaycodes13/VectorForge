import ipaddress

import pytest

from app.api.middleware import resolve_client_ip
from app.core.http_security import parse_trusted_proxy_cidrs
from app.services.pre_auth_rate_limit_service import (
    DEFAULT_PREAUTH_RATE_LIMIT_CAPACITY,
    DEFAULT_PREAUTH_RATE_LIMIT_REFILL_PER_SECOND,
    PreAuthRateLimitConfig,
    hash_client_ip,
    normalize_client_ip,
    resolve_preauth_ip_hash_secret,
    validate_preauth_ip_hash_secret,
)


class TestTrustedProxyCidrParsing:
    def test_defaults_empty_outside_strict_environments(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("VECTORFORGE_TRUSTED_PROXY_CIDRS", raising=False)
        for env in ("local", "development", "test"):
            assert parse_trusted_proxy_cidrs(environment=env) == ()

    @pytest.mark.parametrize("env", ["staging", "production"])
    def test_required_in_strict_environments(
        self, env: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("VECTORFORGE_TRUSTED_PROXY_CIDRS", raising=False)
        with pytest.raises(ValueError, match="VECTORFORGE_TRUSTED_PROXY_CIDRS"):
            parse_trusted_proxy_cidrs(environment=env)

    @pytest.mark.parametrize("env", ["local", "staging", "production"])
    @pytest.mark.parametrize(
        "bad_value",
        [
            "*",
            "172.28.0.0/24,*",
            "172.28.0.0/24,",
            "not-a-cidr",
            "10.0.0.0/99",
            "https://10.0.0.1",
            "CHANGE_ME_CONFIRMED_PROXY_CIDR",
        ],
    )
    def test_rejects_wildcard_and_invalid_cidrs(
        self, env: str, bad_value: str
    ) -> None:
        with pytest.raises(ValueError):
            parse_trusted_proxy_cidrs(bad_value, environment=env)

    def test_parses_single_ips_and_cidrs(self) -> None:
        parsed = parse_trusted_proxy_cidrs(
            "172.28.0.2, 172.28.0.0/24, fd00:1::/64, 172.28.0.2",
            environment="production",
        )
        assert parsed == (
            ipaddress.ip_network("172.28.0.2/32"),
            ipaddress.ip_network("172.28.0.0/24"),
            ipaddress.ip_network("fd00:1::/64"),
        )


class TestPreAuthConfigAndSecret:
    def test_config_defaults_and_env_overrides(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("VECTORFORGE_PREAUTH_RATE_LIMIT_CAPACITY", raising=False)
        monkeypatch.delenv(
            "VECTORFORGE_PREAUTH_RATE_LIMIT_REFILL_PER_SECOND", raising=False
        )
        defaults = PreAuthRateLimitConfig.from_env()
        assert defaults.capacity == DEFAULT_PREAUTH_RATE_LIMIT_CAPACITY
        assert defaults.refill_rate == DEFAULT_PREAUTH_RATE_LIMIT_REFILL_PER_SECOND

        monkeypatch.setenv("VECTORFORGE_PREAUTH_RATE_LIMIT_CAPACITY", "42")
        monkeypatch.setenv(
            "VECTORFORGE_PREAUTH_RATE_LIMIT_REFILL_PER_SECOND", "2.5"
        )
        custom = PreAuthRateLimitConfig.from_env()
        assert custom.capacity == 42
        assert custom.refill_rate == 2.5

    @pytest.mark.parametrize("bad_capacity", [0, -1, True, False, "abc"])
    def test_rejects_invalid_capacity(self, bad_capacity: object) -> None:
        with pytest.raises(ValueError):
            PreAuthRateLimitConfig(capacity=bad_capacity)  # type: ignore[arg-type]

    @pytest.mark.parametrize(
        "bad_refill",
        [0, 0.0, -1.0, float("nan"), float("inf"), True, "nope"],
    )
    def test_rejects_invalid_refill(self, bad_refill: object) -> None:
        with pytest.raises(ValueError):
            PreAuthRateLimitConfig(refill_rate=bad_refill)  # type: ignore[arg-type]

    @pytest.mark.parametrize("env", ["staging", "production"])
    def test_secret_required_in_strict_environments(
        self, env: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("VECTORFORGE_PREAUTH_IP_HASH_SECRET", raising=False)
        with pytest.raises(ValueError, match="VECTORFORGE_PREAUTH_IP_HASH_SECRET"):
            resolve_preauth_ip_hash_secret(environment=env)

    def test_secret_validation_rejects_short_weak_and_never_leaks_secret(
        self,
    ) -> None:
        short = "too-short-secret"
        with pytest.raises(ValueError) as exc_short:
            validate_preauth_ip_hash_secret(short)
        assert short not in str(exc_short.value)

        weak = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
        with pytest.raises(ValueError) as exc_weak:
            validate_preauth_ip_hash_secret(weak)
        assert weak not in str(exc_weak.value)

        placeholder = "CHANGE_ME_strong_random_secret_value_0123456789"
        with pytest.raises(ValueError) as exc_placeholder:
            validate_preauth_ip_hash_secret(placeholder)
        assert placeholder not in str(exc_placeholder.value)

        padded = "  " + "abcdefghijklmnopqrstuvwxyz0123456789"
        with pytest.raises(ValueError):
            validate_preauth_ip_hash_secret(padded)

    def test_ip_normalization_and_hmac_privacy(self) -> None:
        secret = validate_preauth_ip_hash_secret(
            "unit-test-hmac-secret-with-plenty-of-entropy-1234"
        )
        assert normalize_client_ip("0:0:0:0:0:0:0:1") == "::1"
        h1 = hash_client_ip("203.0.113.10", secret)
        h2 = hash_client_ip("0:0:0:0:0:0:0:1", secret)
        h3 = hash_client_ip("::1", secret)
        assert len(h1) == 64
        assert "203.0.113.10" not in h1
        assert h2 == h3


class TestClientIpResolution:
    def test_ignores_forwarded_headers_without_trusted_proxy(self) -> None:
        trusted = parse_trusted_proxy_cidrs("172.28.0.0/24", environment="test")
        scope = {
            "type": "http",
            "client": ("198.51.100.10", 44444),
            "headers": [
                (b"x-forwarded-for", b"1.2.3.4"),
                (b"x-real-ip", b"5.6.7.8"),
                (b"forwarded", b"for=9.9.9.9"),
            ],
        }
        assert resolve_client_ip(scope, trusted) == "198.51.100.10"

    def test_uses_rightmost_untrusted_xff_hop_for_trusted_proxy(self) -> None:
        trusted = parse_trusted_proxy_cidrs("172.28.0.0/24", environment="test")
        scope = {
            "type": "http",
            "client": ("172.28.0.3", 51234),
            "headers": [
                (b"x-forwarded-for", b"9.9.9.9, 198.51.100.42:1234, 172.28.0.2"),
            ],
        }
        assert resolve_client_ip(scope, trusted) == "198.51.100.42"
