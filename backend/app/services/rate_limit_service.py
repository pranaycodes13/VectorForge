import math
import os
import re
import time
from dataclasses import dataclass
from datetime import UTC, datetime

import redis.asyncio as aioredis
from redis.exceptions import RedisError

from app.core.exceptions import RateLimiterUnavailableError
from app.core.metrics import HttpMetrics, get_default_metrics
from app.security.models import AuthenticatedTenant

DEFAULT_KEY_PREFIX = "vf"
REDIS_KEY_PREFIX_ENV_VAR = "VECTORFORGE_REDIS_KEY_PREFIX"
USAGE_RETENTION_SECONDS = 35 * 24 * 60 * 60

ROUTE_CATEGORY_COLLECTIONS = "collections"
ROUTE_CATEGORY_VECTORS = "vectors"
ROUTE_CATEGORY_SEARCH = "search"
ROUTE_CATEGORY_OTHER = "other"

ROUTE_CATEGORIES = frozenset(
    {
        ROUTE_CATEGORY_COLLECTIONS,
        ROUTE_CATEGORY_VECTORS,
        ROUTE_CATEGORY_SEARCH,
        ROUTE_CATEGORY_OTHER,
    }
)

RATE_LIMIT_SCOPES = frozenset(
    {
        "tenant",
        "api_key",
        "search_tenant",
        "search_api_key",
    }
)

_PREFIX_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")


def validate_redis_key_prefix(key_prefix: object) -> str:
    """Validate a Redis namespace prefix without exposing secrets."""
    if not isinstance(key_prefix, str) or not _PREFIX_RE.fullmatch(key_prefix):
        raise ValueError("key_prefix must be 1-32 alphanumeric/_/- chars")
    return key_prefix


def resolve_redis_key_prefix(
    raw_prefix: object | None = None,
    *,
    env_var: str = REDIS_KEY_PREFIX_ENV_VAR,
) -> str:
    """Resolve and validate the Redis key namespace prefix from arg or env."""
    if raw_prefix is not None:
        return validate_redis_key_prefix(raw_prefix)
    env_value = os.getenv(env_var)
    if env_value is None or env_value == "":
        return DEFAULT_KEY_PREFIX
    return validate_redis_key_prefix(env_value)

_TOKEN_BUCKET_AND_USAGE_LUA = """
local category = ARGV[1]
local usage_ttl = tonumber(ARGV[2])
local num_buckets = tonumber(ARGV[3])

local time_reply = redis.call("TIME")
local now_ms = tonumber(time_reply[1]) * 1000 + math.floor(tonumber(time_reply[2]) / 1000)
local now_sec = tonumber(time_reply[1])

local buckets = {}
local denied = false
local rejected_scope = ""
local max_wait = 0.0
local limiting_cap = 0
local min_cap = nil
local max_full_wait = 0.0

for i = 1, num_buckets do
    local base = 3 + (i - 1) * 4
    local scope_name = ARGV[base + 1]
    local capacity = tonumber(ARGV[base + 2])
    local refill = tonumber(ARGV[base + 3])
    local bucket_ttl = tonumber(ARGV[base + 4])
    local bucket_key = KEYS[2 + i]

    local raw = redis.call("HMGET", bucket_key, "tokens", "last_refill_ms")
    local raw_tokens = raw[1]
    local raw_last = raw[2]
    local tokens
    if raw_tokens == false or raw_last == false then
        tokens = capacity
    else
        local elapsed_sec = math.max(0.0, (now_ms - tonumber(raw_last)) / 1000.0)
        tokens = math.min(capacity, tonumber(raw_tokens) + elapsed_sec * refill)
    end

    if min_cap == nil or capacity < min_cap then
        min_cap = capacity
    end

    if tokens < 1.0 then
        local wait_sec = (1.0 - tokens) / refill
        if not denied or wait_sec > max_wait then
            denied = true
            rejected_scope = scope_name
            max_wait = wait_sec
            limiting_cap = capacity
        end
    end

    local full_wait = (capacity - math.max(0.0, tokens - 1.0)) / refill
    if full_wait > max_full_wait then
        max_full_wait = full_wait
    end

    buckets[i] = {
        key = bucket_key,
        tokens = tokens,
        capacity = capacity,
        refill = refill,
        ttl = bucket_ttl,
    }
end

local function record_usage(usage_key, outcome_field)
    redis.call("HINCRBY", usage_key, "attempted", 1)
    redis.call("HINCRBY", usage_key, outcome_field, 1)
    redis.call("HINCRBY", usage_key, "cat:" .. category .. ":attempted", 1)
    redis.call("HINCRBY", usage_key, "cat:" .. category .. ":" .. outcome_field, 1)
    redis.call("EXPIRE", usage_key, usage_ttl)
end

if denied then
    record_usage(KEYS[1], "rejected")
    record_usage(KEYS[2], "rejected")
    local retry_after = math.max(1, math.ceil(max_wait))
    local denied_full_wait = 0.0
    for i = 1, num_buckets do
        local b = buckets[i]
        local w = (b.capacity - b.tokens) / b.refill
        if w > denied_full_wait then
            denied_full_wait = w
        end
    end
    local reset_epoch = now_sec + math.max(retry_after, math.ceil(denied_full_wait))
    return {
        "0",
        rejected_scope,
        tostring(retry_after),
        tostring(limiting_cap),
        "0",
        tostring(reset_epoch),
    }
end

local min_remaining = nil
local eff_limit = nil
for i = 1, num_buckets do
    local b = buckets[i]
    local rem_float = math.max(0.0, b.tokens - 1.0)
    local rem_int = math.floor(rem_float)
    redis.call(
        "HSET",
        b.key,
        "tokens",
        string.format("%.9f", rem_float),
        "last_refill_ms",
        tostring(now_ms)
    )
    redis.call("EXPIRE", b.key, b.ttl)
    if min_remaining == nil or rem_int < min_remaining then
        min_remaining = rem_int
        eff_limit = b.capacity
    end
end

record_usage(KEYS[1], "permitted")
record_usage(KEYS[2], "permitted")

local reset_epoch = now_sec + math.max(1, math.ceil(max_full_wait))
return {
    "1",
    "",
    "0",
    tostring(eff_limit),
    tostring(min_remaining),
    tostring(reset_epoch),
}
"""


def _parse_positive_int(env_var: str, default: int) -> int:
    raw = os.getenv(env_var)
    if raw is None:
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError(f"{env_var} must be a positive integer") from exc
    if value <= 0:
        raise ValueError(f"{env_var} must be a positive integer")
    return value


def _parse_positive_float(env_var: str, default: float) -> float:
    raw = os.getenv(env_var)
    if raw is None:
        return default
    try:
        value = float(raw)
    except ValueError as exc:
        raise ValueError(f"{env_var} must be a positive finite number") from exc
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


@dataclass(frozen=True, slots=True)
class RateLimitConfig:
    """Validated token-bucket limits for tenant and API-key rate limiting."""

    tenant_capacity: int = 300
    tenant_refill_rate: float = 5.0
    api_key_capacity: int = 120
    api_key_refill_rate: float = 2.0
    tenant_search_capacity: int = 60
    tenant_search_refill_rate: float = 1.0
    api_key_search_capacity: int = 30
    api_key_search_refill_rate: float = 0.5

    def __post_init__(self) -> None:
        _validate_positive_int("tenant_capacity", self.tenant_capacity)
        _validate_positive_float("tenant_refill_rate", self.tenant_refill_rate)
        _validate_positive_int("api_key_capacity", self.api_key_capacity)
        _validate_positive_float(
            "api_key_refill_rate", self.api_key_refill_rate
        )
        _validate_positive_int(
            "tenant_search_capacity", self.tenant_search_capacity
        )
        _validate_positive_float(
            "tenant_search_refill_rate", self.tenant_search_refill_rate
        )
        _validate_positive_int(
            "api_key_search_capacity", self.api_key_search_capacity
        )
        _validate_positive_float(
            "api_key_search_refill_rate", self.api_key_search_refill_rate
        )

    @classmethod
    def from_env(cls) -> "RateLimitConfig":
        """Build validated rate-limit configuration from environment variables."""
        return cls(
            tenant_capacity=_parse_positive_int(
                "VECTORFORGE_RATE_LIMIT_TENANT_CAPACITY", 300
            ),
            tenant_refill_rate=_parse_positive_float(
                "VECTORFORGE_RATE_LIMIT_TENANT_REFILL", 5.0
            ),
            api_key_capacity=_parse_positive_int(
                "VECTORFORGE_RATE_LIMIT_KEY_CAPACITY", 120
            ),
            api_key_refill_rate=_parse_positive_float(
                "VECTORFORGE_RATE_LIMIT_KEY_REFILL", 2.0
            ),
            tenant_search_capacity=_parse_positive_int(
                "VECTORFORGE_RATE_LIMIT_TENANT_SEARCH_CAPACITY", 60
            ),
            tenant_search_refill_rate=_parse_positive_float(
                "VECTORFORGE_RATE_LIMIT_TENANT_SEARCH_REFILL", 1.0
            ),
            api_key_search_capacity=_parse_positive_int(
                "VECTORFORGE_RATE_LIMIT_KEY_SEARCH_CAPACITY", 30
            ),
            api_key_search_refill_rate=_parse_positive_float(
                "VECTORFORGE_RATE_LIMIT_KEY_SEARCH_REFILL", 0.5
            ),
        )


@dataclass(frozen=True, slots=True)
class RateLimitDecision:
    """Result of an atomic multi-bucket rate-limit and usage check."""

    allowed: bool
    rejected_scope: str | None
    retry_after: int
    limit: int
    remaining: int
    reset_at: int
    route_category: str


def classify_route_category(route_template: str) -> str:
    """Map a resolved FastAPI route template to a bounded endpoint category."""
    if route_template in ("/collections", "/collections/{collection_name}"):
        return ROUTE_CATEGORY_COLLECTIONS
    if route_template in (
        "/collections/{collection_name}/vectors",
        "/collections/{collection_name}/vectors/batch",
        "/collections/{collection_name}/vectors/{vector_id}",
    ):
        return ROUTE_CATEGORY_VECTORS
    if route_template == "/collections/{collection_name}/search":
        return ROUTE_CATEGORY_SEARCH
    return ROUTE_CATEGORY_OTHER


def _bucket_ttl(capacity: int, refill_rate: float) -> int:
    return max(60, math.ceil(capacity / refill_rate) * 2)


class RateLimitService:
    """Redis-backed distributed token-bucket rate limiter and usage tracker."""

    def __init__(
        self,
        redis_client: aioredis.Redis,
        *,
        config: RateLimitConfig | None = None,
        key_prefix: str | None = None,
        metrics: HttpMetrics | None = None,
    ) -> None:
        resolved_prefix = resolve_redis_key_prefix(key_prefix)
        self._redis = redis_client
        self._config = config or RateLimitConfig()
        self._key_prefix = resolved_prefix
        self._metrics = metrics
        self._script = redis_client.register_script(_TOKEN_BUCKET_AND_USAGE_LUA)

    @property
    def config(self) -> RateLimitConfig:
        return self._config

    @property
    def key_prefix(self) -> str:
        return self._key_prefix

    def _usage_keys(
        self,
        tenant: AuthenticatedTenant,
        day_str: str,
    ) -> tuple[str, str]:
        return (
            f"{self._key_prefix}:usage:tenant:{tenant.tenant_id}:{day_str}",
            f"{self._key_prefix}:usage:key:{tenant.api_key_id}:{day_str}",
        )

    async def check_and_consume(
        self,
        tenant: AuthenticatedTenant,
        route_category: str,
        *,
        now_utc: datetime | None = None,
    ) -> RateLimitDecision:
        """Atomically evaluate all buckets, deduct if allowed, and record usage."""
        if not isinstance(tenant, AuthenticatedTenant):
            raise TypeError("tenant must be an AuthenticatedTenant")
        if route_category not in ROUTE_CATEGORIES:
            raise ValueError(f"Unsupported route category: {route_category}")

        current_utc = (now_utc or datetime.now(UTC)).astimezone(UTC)
        day_str = current_utc.strftime("%Y-%m-%d")
        tenant_usage_key, api_key_usage_key = self._usage_keys(tenant, day_str)

        bucket_specs: list[tuple[str, str, int, float]] = [
            (
                "tenant",
                f"{self._key_prefix}:rl:tenant:{tenant.tenant_id}:overall",
                self._config.tenant_capacity,
                float(self._config.tenant_refill_rate),
            ),
            (
                "api_key",
                f"{self._key_prefix}:rl:key:{tenant.api_key_id}:overall",
                self._config.api_key_capacity,
                float(self._config.api_key_refill_rate),
            ),
        ]
        if route_category == ROUTE_CATEGORY_SEARCH:
            bucket_specs.extend(
                [
                    (
                        "search_tenant",
                        f"{self._key_prefix}:rl:tenant:{tenant.tenant_id}:search",
                        self._config.tenant_search_capacity,
                        float(self._config.tenant_search_refill_rate),
                    ),
                    (
                        "search_api_key",
                        f"{self._key_prefix}:rl:key:{tenant.api_key_id}:search",
                        self._config.api_key_search_capacity,
                        float(self._config.api_key_search_refill_rate),
                    ),
                ]
            )

        keys = [tenant_usage_key, api_key_usage_key] + [
            spec[1] for spec in bucket_specs
        ]
        args: list[str] = [
            route_category,
            str(USAGE_RETENTION_SECONDS),
            str(len(bucket_specs)),
        ]
        for scope_name, _redis_key, capacity, refill in bucket_specs:
            args.extend(
                [
                    scope_name,
                    str(capacity),
                    repr(refill),
                    str(_bucket_ttl(capacity, refill)),
                ]
            )

        metrics = self._metrics or get_default_metrics()
        start = time.perf_counter()
        try:
            raw = await self._script(keys=keys, args=args)
        except (RedisError, OSError) as exc:
            metrics.redis_command_errors_total.labels(
                command="rate_limit_eval"
            ).inc()
            raise RateLimiterUnavailableError(
                "Rate limiting service is unavailable"
            ) from exc
        finally:
            duration = max(0.0, time.perf_counter() - start)
            metrics.redis_command_duration_seconds.labels(
                command="rate_limit_eval"
            ).observe(duration)

        allowed = raw[0] == "1"
        rejected_scope = raw[1] or None
        return RateLimitDecision(
            allowed=allowed,
            rejected_scope=rejected_scope,
            retry_after=int(raw[2]),
            limit=int(raw[3]),
            remaining=int(raw[4]),
            reset_at=int(raw[5]),
            route_category=route_category,
        )
