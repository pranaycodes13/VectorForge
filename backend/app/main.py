from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from redis.exceptions import RedisError
from sqlalchemy.exc import SQLAlchemyError

from app.api.errors import register_exception_handlers
from app.api.middleware import (
    PreAuthRateLimitMiddleware,
    RequestTracingMiddleware,
)
from app.api.routes import api_router
from app.core.http_security import (
    CORS_ALLOW_HEADERS,
    CORS_ALLOW_METHODS,
    CORS_EXPOSE_HEADERS,
    are_docs_enabled,
    parse_allowed_hosts,
    parse_cors_origins,
    parse_trusted_proxy_cidrs,
)
from app.core.logging import configure_logging, get_logger
from app.core.metrics import HttpMetrics, get_default_metrics
from app.core.metrics_middleware import RequestMetricsMiddleware
from app.core.redis import (
    close_redis_client,
    create_redis_client,
    get_environment,
)
from app.core.shutdown_diagnostics import (
    log_shutdown_phase,
    register_shutdown_diagnostics,
)
from app.database.session import (
    get_default_engine,
    get_default_session_factory,
)
from app.services.pre_auth_rate_limit_service import (
    PreAuthRateLimitConfig,
    resolve_preauth_ip_hash_secret,
    validate_preauth_ip_hash_secret,
)
from app.services.rate_limit_service import (
    RateLimitConfig,
    resolve_redis_key_prefix,
)
from app.services.resource_monitor import (
    ResourceMonitor,
    parse_monitor_interval_from_env,
)

_lifecycle_logger = get_logger("lifecycle")

_CLEANUP_EXCEPTIONS = (
    RedisError,
    SQLAlchemyError,
    OSError,
    RuntimeError,
    ValueError,
    TypeError,
    TimeoutError,
    AttributeError,
    LookupError,
)


def _get_initialized_default_engine():
    if (
        hasattr(get_default_engine, "cache_info")
        and get_default_engine.cache_info().currsize > 0
    ):
        return get_default_engine()
    return None


@asynccontextmanager
async def _lifespan(application: FastAPI) -> AsyncIterator[None]:
    """Manage Redis client, resource monitor, and lazy DB engine lifecycle."""
    active_exception = False
    cleanup_errors: list[Exception] = []
    shutdown_start_mono: float | None = None

    register_shutdown_diagnostics()
    log_shutdown_phase("lifespan_startup", include_threads=True)

    try:
        if getattr(application.state, "redis", None) is None:
            redis_url = getattr(application.state, "redis_url", None)
            application.state.redis = create_redis_client(redis_url)

        state_metrics = getattr(application.state, "metrics", None)
        target_metrics = (
            state_metrics
            if isinstance(state_metrics, HttpMetrics)
            else get_default_metrics()
        )
        monitor = ResourceMonitor(
            redis_provider=lambda: getattr(application.state, "redis", None),
            engine_provider=_get_initialized_default_engine,
            metrics=target_metrics,
            interval_seconds=getattr(
                application.state,
                "monitor_interval_seconds",
                parse_monitor_interval_from_env(),
            ),
        )
        application.state.resource_monitor = monitor
        monitor.start()
        yield
    except BaseException:
        active_exception = True
        raise
    finally:
        shutdown_start_mono = log_shutdown_phase("shutdown_started")

        # 1. Stop periodic ResourceMonitor task independently.
        log_shutdown_phase(
            "resource_monitor_shutdown_started",
            since_monotonic=shutdown_start_mono,
        )
        monitor_ref = getattr(application.state, "resource_monitor", None)
        application.state.resource_monitor = None
        if monitor_ref is not None:
            try:
                await monitor_ref.stop()
            except _CLEANUP_EXCEPTIONS as exc:
                cleanup_errors.append(exc)
                _lifecycle_logger.error(
                    "lifecycle.monitor_shutdown_failed",
                    extra={
                        "event": "lifecycle.monitor_shutdown_failed",
                        "error_type": type(exc).__name__,
                    },
                )
        log_shutdown_phase(
            "resource_monitor_shutdown_completed",
            since_monotonic=shutdown_start_mono,
            include_threads=True,
        )

        # 2. Close shared Redis client/pool independently.
        redis_client = getattr(application.state, "redis", None)
        application.state.redis = None
        application.state.rate_limit_service = None
        if redis_client is not None:
            try:
                await close_redis_client(redis_client)
            except _CLEANUP_EXCEPTIONS as exc:
                cleanup_errors.append(exc)
                _lifecycle_logger.error(
                    "lifecycle.redis_shutdown_failed",
                    extra={
                        "event": "lifecycle.redis_shutdown_failed",
                        "error_type": type(exc).__name__,
                    },
                )
        log_shutdown_phase(
            "redis_shutdown_completed",
            since_monotonic=shutdown_start_mono,
            include_threads=True,
        )

        # 3. Dispose PostgreSQL engine only if initialized, clearing caches safely.
        engine = _get_initialized_default_engine()
        if engine is not None:
            try:
                engine.dispose()
            except _CLEANUP_EXCEPTIONS as exc:
                cleanup_errors.append(exc)
                _lifecycle_logger.error(
                    "lifecycle.postgres_shutdown_failed",
                    extra={
                        "event": "lifecycle.postgres_shutdown_failed",
                        "error_type": type(exc).__name__,
                    },
                )
            finally:
                if hasattr(get_default_session_factory, "cache_clear"):
                    get_default_session_factory.cache_clear()
                if hasattr(get_default_engine, "cache_clear"):
                    get_default_engine.cache_clear()
        log_shutdown_phase(
            "postgres_disposal_completed",
            since_monotonic=shutdown_start_mono,
            include_threads=True,
        )

        log_shutdown_phase(
            "lifespan_shutdown_completed",
            since_monotonic=shutdown_start_mono,
            include_threads=True,
        )

        if cleanup_errors and not active_exception:
            if len(cleanup_errors) == 1:
                raise cleanup_errors[0]
            raise ExceptionGroup(
                "Application shutdown cleanup failed",
                cleanup_errors,
            )


def create_app(
    *,
    metrics: HttpMetrics | None = None,
    redis_url: str | None = None,
    rate_limit_config: RateLimitConfig | None = None,
    rate_limit_key_prefix: str | None = None,
    monitor_interval_seconds: float | None = None,
    allowed_hosts: Sequence[str] | None = None,
    cors_origins: Sequence[str] | None = None,
    docs_enabled: bool | None = None,
    trusted_proxy_cidrs: Sequence[str] | None = None,
    pre_auth_rate_limit_config: PreAuthRateLimitConfig | None = None,
    pre_auth_ip_hash_secret: bytes | str | None = None,
) -> FastAPI:
    """Create and configure the VectorForge FastAPI application."""
    configure_logging()
    environment = get_environment()

    if allowed_hosts is not None:
        if not allowed_hosts:
            raise ValueError("allowed_hosts must not be empty.")
        resolved_allowed_hosts = parse_allowed_hosts(
            ",".join(allowed_hosts),
            environment=environment,
        )
    else:
        resolved_allowed_hosts = parse_allowed_hosts(environment=environment)

    if cors_origins is not None:
        resolved_cors_origins = (
            parse_cors_origins(
                ",".join(cors_origins),
                environment=environment,
            )
            if cors_origins
            else ()
        )
    else:
        resolved_cors_origins = parse_cors_origins(environment=environment)

    if trusted_proxy_cidrs is not None:
        resolved_trusted_proxy_cidrs = (
            parse_trusted_proxy_cidrs(
                ",".join(trusted_proxy_cidrs),
                environment=environment,
            )
            if trusted_proxy_cidrs
            else ()
        )
    else:
        resolved_trusted_proxy_cidrs = parse_trusted_proxy_cidrs(
            environment=environment
        )

    resolved_pre_auth_config = (
        pre_auth_rate_limit_config or PreAuthRateLimitConfig.from_env()
    )
    resolved_ip_hash_secret = (
        validate_preauth_ip_hash_secret(pre_auth_ip_hash_secret)
        if pre_auth_ip_hash_secret is not None
        else resolve_preauth_ip_hash_secret(environment=environment)
    )

    resolved_key_prefix = resolve_redis_key_prefix(rate_limit_key_prefix)
    resolved_docs_enabled = (
        docs_enabled
        if docs_enabled is not None
        else are_docs_enabled(environment=environment)
    )

    target_metrics = metrics or get_default_metrics()
    application = FastAPI(
        title="VectorForge",
        description="Python-first vector database and retrieval engine.",
        version="0.1.0",
        docs_url="/docs" if resolved_docs_enabled else None,
        redoc_url="/redoc" if resolved_docs_enabled else None,
        openapi_url="/openapi.json" if resolved_docs_enabled else None,
        lifespan=_lifespan,
    )
    application.state.metrics = target_metrics
    application.state.redis = None
    application.state.redis_url = redis_url
    application.state.rate_limit_config = (
        rate_limit_config or RateLimitConfig.from_env()
    )
    application.state.rate_limit_key_prefix = resolved_key_prefix
    application.state.rate_limit_service = None
    application.state.pre_auth_rate_limit_config = resolved_pre_auth_config
    application.state.pre_auth_rate_limit_service = None
    application.state.trusted_proxy_cidrs = resolved_trusted_proxy_cidrs
    application.state.monitor_interval_seconds = (
        monitor_interval_seconds
        if monitor_interval_seconds is not None
        else parse_monitor_interval_from_env()
    )
    application.state.resource_monitor = None
    application.state.allowed_hosts = resolved_allowed_hosts
    application.state.cors_origins = resolved_cors_origins
    application.state.docs_enabled = resolved_docs_enabled
    register_exception_handlers(application)
    application.add_middleware(
        PreAuthRateLimitMiddleware,
        trusted_proxy_cidrs=resolved_trusted_proxy_cidrs,
        config=resolved_pre_auth_config,
        ip_hash_secret=resolved_ip_hash_secret,
        key_prefix=resolved_key_prefix,
        metrics=target_metrics,
    )
    if resolved_cors_origins:
        application.add_middleware(
            CORSMiddleware,
            allow_origins=list(resolved_cors_origins),
            allow_credentials=False,
            allow_methods=list(CORS_ALLOW_METHODS),
            allow_headers=list(CORS_ALLOW_HEADERS),
            expose_headers=list(CORS_EXPOSE_HEADERS),
        )
    application.add_middleware(RequestMetricsMiddleware, metrics=target_metrics)
    application.add_middleware(RequestTracingMiddleware)
    application.add_middleware(
        TrustedHostMiddleware,
        allowed_hosts=list(resolved_allowed_hosts),
        www_redirect=False,
    )
    application.include_router(api_router)
    register_shutdown_diagnostics()
    log_shutdown_phase("process_startup", include_threads=True)
    return application


app = create_app()
