from collections.abc import Callable
from typing import Annotated

import redis.asyncio as aioredis
from fastapi import Depends, Request, Response, Security
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session, sessionmaker

import app.database.session as db_session
from app.core.exceptions import AuthenticationError, RateLimitExceededError
from app.core.metrics import HttpMetrics, get_default_metrics
from app.core.metrics_middleware import resolve_http_route_template
from app.core.redis import create_redis_client
from app.database.session import get_db
from app.security.models import AuthenticatedTenant
from app.services.auth_service import AuthService
from app.services.rate_limit_service import (
    DEFAULT_KEY_PREFIX,
    RateLimitConfig,
    RateLimitService,
    classify_route_category,
)
from app.services.search_service import VectorSearchService

DbSession = Annotated[Session, Depends(get_db)]

_bearer_scheme = HTTPBearer(auto_error=False)


def get_default_session_factory() -> sessionmaker[Session] | Callable[[], Session]:
    """Provide the current shared session factory dynamically."""
    return db_session.get_default_session_factory()


def get_auth_session_factory() -> sessionmaker[Session] | Callable[[], Session]:
    """Provide the session factory used for short-lived authentication."""
    return db_session.get_default_session_factory()


def get_readiness_session_factory() -> (
    sessionmaker[Session] | Callable[[], Session]
):
    """Provide the session factory used for short-lived readiness probes."""
    return db_session.get_default_session_factory()


def get_current_tenant(
    credentials: Annotated[
        HTTPAuthorizationCredentials | None,
        Security(_bearer_scheme),
    ],
    session_factory: Annotated[
        sessionmaker[Session] | Callable[[], Session],
        Depends(get_auth_session_factory),
    ],
) -> AuthenticatedTenant:
    """Authenticate a Bearer API key using a short-lived closed Session."""
    if credentials is None or not credentials.credentials:
        raise AuthenticationError("Authentication credentials required")
    session = session_factory()
    try:
        return AuthService(session).authenticate(credentials.credentials)
    finally:
        session.close()


AuthenticatedTenantDep = Annotated[
    AuthenticatedTenant, Depends(get_current_tenant)
]


def get_redis_client(request: Request) -> aioredis.Redis:
    """Return the shared app-scoped async Redis client."""
    client = getattr(request.app.state, "redis", None)
    if client is None:
        redis_url = getattr(request.app.state, "redis_url", None)
        client = create_redis_client(redis_url)
        request.app.state.redis = client
    return client


def get_rate_limit_service(
    request: Request,
    redis_client: Annotated[aioredis.Redis, Depends(get_redis_client)],
) -> RateLimitService:
    """Provide the shared RateLimitService bound to the app Redis client."""
    cached = getattr(request.app.state, "rate_limit_service", None)
    if (
        isinstance(cached, RateLimitService)
        and cached._redis is redis_client
    ):
        return cached

    config = getattr(request.app.state, "rate_limit_config", None)
    key_prefix = getattr(
        request.app.state, "rate_limit_key_prefix", DEFAULT_KEY_PREFIX
    )
    state_metrics = getattr(request.app.state, "metrics", None)
    metrics = (
        state_metrics
        if isinstance(state_metrics, HttpMetrics)
        else get_default_metrics()
    )
    service = RateLimitService(
        redis_client,
        config=config or RateLimitConfig.from_env(),
        key_prefix=key_prefix,
        metrics=metrics,
    )
    request.app.state.rate_limit_service = service
    return service


async def get_rate_limited_tenant(
    request: Request,
    response: Response,
    current_tenant: AuthenticatedTenantDep,
    rate_limit_service: Annotated[
        RateLimitService, Depends(get_rate_limit_service)
    ],
) -> AuthenticatedTenant:
    """Enforce distributed Redis rate limits after API-key authentication."""
    route_template = resolve_http_route_template(request.scope)
    category = classify_route_category(route_template)
    decision = await rate_limit_service.check_and_consume(
        current_tenant,
        category,
    )
    if not decision.allowed:
        state_metrics = getattr(request.app.state, "metrics", None)
        metrics = (
            state_metrics
            if isinstance(state_metrics, HttpMetrics)
            else get_default_metrics()
        )
        metrics.rate_limit_rejections_total.labels(
            scope=decision.rejected_scope or "tenant",
            route_category=decision.route_category,
        ).inc()
        raise RateLimitExceededError(
            retry_after=decision.retry_after,
            limit=decision.limit,
            remaining=decision.remaining,
            reset=decision.reset_at,
        )

    response.headers["X-RateLimit-Limit"] = str(decision.limit)
    response.headers["X-RateLimit-Remaining"] = str(decision.remaining)
    response.headers["X-RateLimit-Reset"] = str(decision.reset_at)
    return current_tenant


RateLimitedTenantDep = Annotated[
    AuthenticatedTenant, Depends(get_rate_limited_tenant)
]


def get_vector_search_service() -> VectorSearchService:
    """Provide a VectorSearchService bound to the shared session factory."""
    return VectorSearchService(get_default_session_factory())


SearchServiceDep = Annotated[
    VectorSearchService, Depends(get_vector_search_service)
]

__all__ = [
    "DbSession",
    "SearchServiceDep",
    "get_auth_session_factory",
    "get_db",
    "get_default_session_factory",
    "get_readiness_session_factory",
    "get_vector_search_service",
]
