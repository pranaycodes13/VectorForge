import hashlib
import hmac
import ipaddress
import math
import os
import time
from dataclasses import dataclass

import redis.asyncio as aioredis
from redis.exceptions import RedisError

from app.core.exceptions import RateLimiterUnavailableError
from app.core.http_security import STRICT_ENVIRONMENTS
from app.core.metrics import HttpMetrics, get_default_metrics
from app.core.redis import VALID_ENVIRONMENTS, get_environment
from app.services.rate_limit_service import resolve_redis_key_prefix

DEFAULT_PREAUTH_RATE_LIMIT_CAPACITY = 300
DEFAULT_PREAUTH_RATE_LIMIT_REFILL_PER_SECOND = 5.0

PREAUTH_CAPACITY_ENV_VAR = "VECTORFORGE_PREAUTH_RATE_LIMIT_CAPACITY"
PREAUTH_REFILL_ENV_VAR = "VECTORFORGE_PREAUTH_RATE_LIMIT_REFILL_PER_SECOND"
PREAUTH_IP_HASH_SECRET_ENV_VAR = "VECTORFORGE_PREAUTH_IP_HASH_SECRET"
MIN_PREAUTH_IP_HASH_SECRET_BYTES = 32

_NONPROD_DEFAULT_IP_HASH_SECRET = (
    "vectorforge-nonprod-local-preauth-hmac-key-0001"
)
_PLACEHOLDER_MARKERS: tuple[str, ...] = ("change_me", "changeme", "replace-with")

_PREAUTH_TOKEN_BUCKET_LUA = """
local key = KEYS[1]
local capacity = tonumber(ARGV[1])
local refill = tonumber(ARGV[2])
local bucket_ttl = tonumber(ARGV[3])

local time_reply = redis.call("TIME")
local now_ms = tonumber(time_reply[1]) * 1000 + math.floor(tonumber(time_reply[2]) / 1000)
local now_sec = tonumber(time_reply[1])

local raw = redis.call("HMGET", key, "tokens", "last_refill_ms")
local raw_tokens = raw[1]
local raw_last = raw[2]
local tokens
if raw_tokens == false or raw_last == false then
    tokens = capacity
else
    local elapsed_sec = math.max(0.0, (now_ms - tonumber(raw_last)) / 1000.0)
    tokens = math.min(capacity, tonumber(raw_tokens) + elapsed_sec * refill)
end

if tokens < 1.0 then
    local wait_sec = (1.0 - tokens) / refill
    local retry_after = math.max(1, math.ceil(wait_sec))
    local full_wait = math.max(1, math.ceil((capacity - tokens) / refill))
    return {
        "0",
        tostring(retry_after),
        tostring(capacity),
        "0",
        tostring(now_sec + full_wait),
    }
end

local rem_float = math.max(0.0, tokens - 1.0)
local rem_int = math.floor(rem_float)
redis.call(
    "HSET",
    key,
    "tokens",
    string.format("%.9f", rem_float),
    "last_refill_ms",
    tostring(now_ms)
)
redis.call("EXPIRE", key, bucket_ttl)

local full_wait = math.max(1, math.ceil((capacity - rem_float) / refill))
return {
    "1",
    "0",
    tostring(capacity),
    tostring(rem_int),
    tostring(now_sec + full_wait),
}
"""


def _parse_positive_int(env_var: str, default: int) -> int:
    raw = os.getenv(env_var)
    if raw is None:
        return default
    stripped = raw.strip()
    if not stripped:
        raise ValueError(f"{env_var} must be a positive integer")
    try:
        value = int(stripped)
    except ValueError as exc:
        raise ValueError(f"{env_var} must be a positive integer") from exc
    if value <= 0:
        raise ValueError(f"{env_var} must be a positive integer")
    return value


def _parse_positive_float(env_var: str, default: float) -> float:
    raw = os.getenv(env_var)
    if raw is None:
        return default
    stripped = raw.strip()
    if not stripped:
        raise ValueError(f"{env_var} must be a positive finite number")
    try:
        value = float(stripped)
    except ValueError as exc:
        raise ValueError(
            f"{env_var} must be a positive finite number"
        ) from exc
    if not math.isfinite(value) or value <= 0.0:
        raise ValueError(f"{env_var} must be a positive finite number")
    return value


def _validate_positive_int(name: str, value: object) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{name} must be a positive integer")


def _validate_positive_float(name: str, value: object) -> None:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(float(value))
        or float(value) <= 0.0
    ):
        raise ValueError(f"{name} must be a positive finite number")


def _resolve_environment(environment: str | None) -> str:
    if environment is None:
        return get_environment()
    normalized = environment.strip().lower()
    if normalized not in VALID_ENVIRONMENTS:
        allowed = ", ".join(sorted(VALID_ENVIRONMENTS))
        raise ValueError(
            f"Unsupported VECTORFORGE_ENVIRONMENT value '{environment}'. "
            f"Expected one of: {allowed}."
        )
    return normalized


def validate_preauth_ip_hash_secret(raw_secret: object) -> bytes:
    """Validate and encode a high-entropy HMAC secret without exposing its value."""
    if isinstance(raw_secret, bytes):
        if len(raw_secret) < MIN_PREAUTH_IP_HASH_SECRET_BYTES:
            raise ValueError(
                f"{PREAUTH_IP_HASH_SECRET_ENV_VAR} must be at least "
                f"{MIN_PREAUTH_IP_HASH_SECRET_BYTES} bytes."
            )
        if len(set(raw_secret)) < 8:
            raise ValueError(
                f"{PREAUTH_IP_HASH_SECRET_ENV_VAR} has insufficient entropy."
            )
        return raw_secret

    if not isinstance(raw_secret, str) or not raw_secret.strip():
        raise ValueError(
            f"{PREAUTH_IP_HASH_SECRET_ENV_VAR} must be a non-empty string."
        )
    if raw_secret != raw_secret.strip():
        raise ValueError(
            f"{PREAUTH_IP_HASH_SECRET_ENV_VAR} must not have leading or trailing whitespace."
        )

    encoded = raw_secret.encode("utf-8")
    if len(encoded) < MIN_PREAUTH_IP_HASH_SECRET_BYTES:
        raise ValueError(
            f"{PREAUTH_IP_HASH_SECRET_ENV_VAR} must be at least "
            f"{MIN_PREAUTH_IP_HASH_SECRET_BYTES} bytes."
        )
    if len(set(raw_secret)) < 8:
        raise ValueError(
            f"{PREAUTH_IP_HASH_SECRET_ENV_VAR} has insufficient entropy."
        )
    lowered = raw_secret.lower()
    if any(marker in lowered for marker in _PLACEHOLDER_MARKERS):
        raise ValueError(
            f"{PREAUTH_IP_HASH_SECRET_ENV_VAR} must not use a placeholder value."
        )
    return encoded


def resolve_preauth_ip_hash_secret(
    raw_secret: object | None = None,
    *,
    environment: str | None = None,
) -> bytes:
    """Resolve and validate the dedicated pre-auth IP HMAC secret."""
    env = _resolve_environment(environment)
    candidate = (
        os.getenv(PREAUTH_IP_HASH_SECRET_ENV_VAR)
        if raw_secret is None
        else raw_secret
    )

    if candidate is None or (isinstance(candidate, str) and not candidate.strip()):
        if env in STRICT_ENVIRONMENTS:
            raise ValueError(
                f"{PREAUTH_IP_HASH_SECRET_ENV_VAR} must be configured when "
                f"VECTORFORGE_ENVIRONMENT is '{env}'."
            )
        return _NONPROD_DEFAULT_IP_HASH_SECRET.encode("utf-8")

    return validate_preauth_ip_hash_secret(candidate)


def normalize_client_ip(client_ip: object) -> str:
    """Normalize an IPv4/IPv6 address string or fallback token consistently."""
    if not isinstance(client_ip, str) or not client_ip.strip():
        return "unknown"
    candidate = client_ip.strip()
    try:
        return ipaddress.ip_address(candidate).compressed
    except ValueError:
        return candidate.lower()


def hash_client_ip(client_ip: object, secret: bytes) -> str:
    """Compute a privacy-preserving HMAC-SHA256 digest for ``client_ip``."""
    normalized = normalize_client_ip(client_ip)
    return hmac.new(
        secret, normalized.encode("utf-8"), hashlib.sha256
    ).hexdigest()


@dataclass(frozen=True, slots=True)
class PreAuthRateLimitConfig:
    """Validated token-bucket limits for pre-authentication IP throttling."""

    capacity: int = DEFAULT_PREAUTH_RATE_LIMIT_CAPACITY
    refill_rate: float = DEFAULT_PREAUTH_RATE_LIMIT_REFILL_PER_SECOND

    def __post_init__(self) -> None:
        _validate_positive_int("capacity", self.capacity)
        _validate_positive_float("refill_rate", self.refill_rate)

    @classmethod
    def from_env(cls) -> "PreAuthRateLimitConfig":
        """Build validated pre-auth rate-limit settings from environment."""
        return cls(
            capacity=_parse_positive_int(
                PREAUTH_CAPACITY_ENV_VAR,
                DEFAULT_PREAUTH_RATE_LIMIT_CAPACITY,
            ),
            refill_rate=_parse_positive_float(
                PREAUTH_REFILL_ENV_VAR,
                DEFAULT_PREAUTH_RATE_LIMIT_REFILL_PER_SECOND,
            ),
        )


@dataclass(frozen=True, slots=True)
class PreAuthRateLimitDecision:
    """Result of an atomic Redis pre-authentication IP rate-limit check."""

    allowed: bool
    retry_after: int
    limit: int
    remaining: int
    reset_at: int


def _bucket_ttl(capacity: int, refill_rate: float) -> int:
    return max(60, math.ceil(capacity / refill_rate) * 2)


class PreAuthRateLimitService:
    """Redis-backed distributed pre-authentication IP token-bucket limiter."""

    def __init__(
        self,
        redis_client: aioredis.Redis,
        *,
        config: PreAuthRateLimitConfig | None = None,
        ip_hash_secret: bytes | str | None = None,
        key_prefix: str | None = None,
        metrics: HttpMetrics | None = None,
    ) -> None:
        resolved_prefix = resolve_redis_key_prefix(key_prefix)
        self._redis = redis_client
        self._config = config or PreAuthRateLimitConfig()
        self._ip_hash_secret = (
            validate_preauth_ip_hash_secret(ip_hash_secret)
            if ip_hash_secret is not None
            else resolve_preauth_ip_hash_secret()
        )
        self._key_prefix = resolved_prefix
        self._metrics = metrics
        self._script = redis_client.register_script(_PREAUTH_TOKEN_BUCKET_LUA)

    def __repr__(self) -> str:
        return (
            f"PreAuthRateLimitService(key_prefix={self._key_prefix!r}, "
            f"config={self._config!r}, secret=<redacted>)"
        )

    @property
    def config(self) -> PreAuthRateLimitConfig:
        return self._config

    @property
    def key_prefix(self) -> str:
        return self._key_prefix

    def build_redis_key(self, client_ip: object) -> str:
        """Build the namespaced Redis key containing only an HMAC digest."""
        ip_digest = hash_client_ip(client_ip, self._ip_hash_secret)
        return f"{self._key_prefix}:preauth:ip:{ip_digest}"

    async def check_and_consume(
        self,
        client_ip: object,
    ) -> PreAuthRateLimitDecision:
        """Atomically evaluate and consume one token for ``client_ip``."""
        redis_key = self.build_redis_key(client_ip)
        ttl_seconds = _bucket_ttl(
            self._config.capacity, float(self._config.refill_rate)
        )
        args = [
            str(self._config.capacity),
            repr(float(self._config.refill_rate)),
            str(ttl_seconds),
        ]

        metrics = self._metrics or get_default_metrics()
        start = time.perf_counter()
        try:
            raw = await self._script(keys=[redis_key], args=args)
        except (RedisError, OSError) as exc:
            metrics.redis_command_errors_total.labels(
                command="pre_auth_rate_limit_eval"
            ).inc()
            raise RateLimiterUnavailableError(
                "Rate limiting service is unavailable"
            ) from exc
        finally:
            duration = max(0.0, time.perf_counter() - start)
            metrics.redis_command_duration_seconds.labels(
                command="pre_auth_rate_limit_eval"
            ).observe(duration)

        return PreAuthRateLimitDecision(
            allowed=(raw[0] == "1"),
            retry_after=int(raw[1]),
            limit=int(raw[2]),
            remaining=int(raw[3]),
            reset_at=int(raw[4]),
        )
