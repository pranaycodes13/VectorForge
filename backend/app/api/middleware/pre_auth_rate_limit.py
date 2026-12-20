import contextlib
import ipaddress
from collections.abc import Sequence

import redis.asyncio as aioredis
from fastapi import Request, status
from fastapi.responses import JSONResponse
from redis.exceptions import RedisError
from starlette.types import ASGIApp, Receive, Scope, Send

from app.api.dependencies import get_redis_client
from app.core.exceptions import RateLimiterUnavailableError
from app.core.http_security import TrustedProxyNetwork
from app.core.metrics import HttpMetrics, get_default_metrics
from app.core.metrics_middleware import resolve_http_route_template
from app.core.redis import close_redis_client, create_redis_client
from app.services.pre_auth_rate_limit_service import (
    PreAuthRateLimitConfig,
    PreAuthRateLimitService,
    normalize_client_ip,
    resolve_preauth_ip_hash_secret,
)
from app.services.rate_limit_service import (
    DEFAULT_KEY_PREFIX,
    classify_route_category,
)

PREAUTH_EXEMPT_PATHS: frozenset[str] = frozenset(
    {"/health", "/health/ready", "/metrics"}
)
PREAUTH_REJECTION_SCOPE = "pre_auth_ip"


def _strip_optional_port(raw_host: str) -> str:
    candidate = raw_host.strip()
    if candidate.startswith("["):
        end_bracket = candidate.find("]")
        if end_bracket != -1:
            return candidate[1:end_bracket]
        return candidate
    if candidate.count(":") == 1:
        host, _port = candidate.rsplit(":", 1)
        return host
    return candidate


def _is_trusted_proxy(
    raw_ip: str,
    trusted_proxy_cidrs: Sequence[TrustedProxyNetwork],
) -> bool:
    if not trusted_proxy_cidrs:
        return False
    try:
        addr = ipaddress.ip_address(raw_ip)
    except ValueError:
        return False
    return any(addr in network for network in trusted_proxy_cidrs)


def resolve_client_ip(
    scope: Scope,
    trusted_proxy_cidrs: Sequence[TrustedProxyNetwork],
) -> str:
    """Resolve client IP, trusting X-Forwarded-For only from allowlisted proxies."""
    client = scope.get("client")
    peer_host = (
        client[0]
        if isinstance(client, (tuple, list))
        and len(client) >= 1
        and isinstance(client[0], str)
        and client[0].strip()
        else "unknown"
    )
    normalized_peer = normalize_client_ip(peer_host)

    if not _is_trusted_proxy(normalized_peer, trusted_proxy_cidrs):
        return normalized_peer

    forwarded_parts: list[str] = []
    for header_name, header_value in scope.get("headers", ()):
        if header_name.lower() == b"x-forwarded-for":
            decoded = header_value.decode("latin1")
            for item in decoded.split(","):
                stripped = item.strip()
                if stripped:
                    forwarded_parts.append(stripped)

    if not forwarded_parts:
        return normalized_peer

    leftmost_valid: str | None = None
    for raw_hop in reversed(forwarded_parts):
        candidate = _strip_optional_port(raw_hop)
        try:
            parsed_ip = ipaddress.ip_address(candidate)
        except ValueError:
            return normalized_peer
        compressed = parsed_ip.compressed
        leftmost_valid = compressed
        if not _is_trusted_proxy(compressed, trusted_proxy_cidrs):
            return compressed

    return leftmost_valid or normalized_peer


class PreAuthRateLimitMiddleware:
    """ASGI middleware enforcing per-IP Redis token-bucket limits before auth."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        trusted_proxy_cidrs: Sequence[TrustedProxyNetwork] = (),
        config: PreAuthRateLimitConfig | None = None,
        ip_hash_secret: bytes | None = None,
        key_prefix: str | None = None,
        metrics: HttpMetrics | None = None,
    ) -> None:
        self.app = app
        self._trusted_proxy_cidrs = tuple(trusted_proxy_cidrs)
        self._explicit_config = config
        self._explicit_secret = ip_hash_secret
        self._explicit_key_prefix = key_prefix
        self._explicit_metrics = metrics

    def _get_metrics(self, scope: Scope) -> HttpMetrics:
        if self._explicit_metrics is not None:
            return self._explicit_metrics
        application = scope.get("app")
        app_state = getattr(application, "state", None)
        state_metrics = getattr(app_state, "metrics", None)
        if isinstance(state_metrics, HttpMetrics):
            return state_metrics
        return get_default_metrics()

    def _resolve_redis_client(self, scope: Scope) -> tuple[aioredis.Redis, bool]:
        application = scope.get("app")
        overrides = getattr(application, "dependency_overrides", None)
        if isinstance(overrides, dict) and get_redis_client in overrides:
            provider = overrides[get_redis_client]
            try:
                return provider(), False
            except TypeError:
                return provider(Request(scope)), False

        app_state = getattr(application, "state", None)
        client = getattr(app_state, "redis", None)
        if client is not None:
            return client, False

        redis_url = getattr(app_state, "redis_url", None)
        return create_redis_client(redis_url), True

    def _get_service(
        self,
        scope: Scope,
        redis_client: aioredis.Redis,
        metrics: HttpMetrics,
        *,
        allow_cache: bool,
    ) -> PreAuthRateLimitService:
        application = scope.get("app")
        app_state = getattr(application, "state", None)
        if allow_cache:
            cached = getattr(app_state, "pre_auth_rate_limit_service", None)
            if (
                isinstance(cached, PreAuthRateLimitService)
                and cached._redis is redis_client
            ):
                return cached

        config = self._explicit_config or getattr(
            app_state, "pre_auth_rate_limit_config", None
        )
        secret = self._explicit_secret or getattr(
            app_state, "pre_auth_ip_hash_secret", None
        )
        key_prefix = self._explicit_key_prefix or getattr(
            app_state, "rate_limit_key_prefix", DEFAULT_KEY_PREFIX
        )
        service = PreAuthRateLimitService(
            redis_client,
            config=config or PreAuthRateLimitConfig(),
            ip_hash_secret=secret or resolve_preauth_ip_hash_secret(),
            key_prefix=key_prefix,
            metrics=metrics,
        )
        if allow_cache and app_state is not None:
            app_state.pre_auth_rate_limit_service = service
        return service

    async def __call__(
        self,
        scope: Scope,
        receive: Receive,
        send: Send,
    ) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        if scope.get("path") in PREAUTH_EXEMPT_PATHS:
            await self.app(scope, receive, send)
            return

        metrics = self._get_metrics(scope)
        client_ip = resolve_client_ip(scope, self._trusted_proxy_cidrs)
        ephemeral_client: aioredis.Redis | None = None

        try:
            redis_client, is_ephemeral = self._resolve_redis_client(scope)
            if is_ephemeral:
                ephemeral_client = redis_client
            service = self._get_service(
                scope,
                redis_client,
                metrics,
                allow_cache=not is_ephemeral,
            )
            decision = await service.check_and_consume(client_ip)
        except (RateLimiterUnavailableError, RedisError, OSError):
            response = JSONResponse(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                content={"detail": "Rate limiting service is unavailable"},
            )
            await response(scope, receive, send)
            return
        finally:
            if ephemeral_client is not None:
                with contextlib.suppress(RedisError, OSError):
                    await close_redis_client(ephemeral_client)

        if not decision.allowed:
            route_template = resolve_http_route_template(scope)
            route_category = classify_route_category(route_template)
            metrics.rate_limit_rejections_total.labels(
                scope=PREAUTH_REJECTION_SCOPE,
                route_category=route_category,
            ).inc()
            response = JSONResponse(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                content={"detail": "Rate limit exceeded"},
                headers={
                    "Retry-After": str(decision.retry_after),
                    "X-RateLimit-Limit": str(decision.limit),
                    "X-RateLimit-Remaining": str(decision.remaining),
                    "X-RateLimit-Reset": str(decision.reset_at),
                },
            )
            await response(scope, receive, send)
            return

        await self.app(scope, receive, send)
