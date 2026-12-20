import asyncio
import contextlib
import inspect
from collections.abc import Callable
from typing import Annotated

import anyio
import redis.asyncio as aioredis
from fastapi import APIRouter, Depends, Request, status
from fastapi.responses import JSONResponse
from redis.exceptions import RedisError
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.api.dependencies import (
    get_readiness_session_factory,
    get_redis_client,
)
from app.core.exceptions import RateLimiterUnavailableError, StorageError
from app.core.redis import get_readiness_timeout_seconds

router = APIRouter(tags=["health"])


def _probe_postgres_sync(
    session_factory: sessionmaker[Session] | Callable[[], Session],
) -> str:
    session: Session | None = None
    try:
        session = session_factory()
        result = session.execute(text("SELECT 1")).scalar_one()
        return "ok" if result == 1 else "unavailable"
    except (
        SQLAlchemyError,
        StorageError,
        TimeoutError,
        OSError,
        RuntimeError,
        ValueError,
        TypeError,
    ):
        return "unavailable"
    finally:
        if session is not None:
            with contextlib.suppress(
                SQLAlchemyError,
                OSError,
                RuntimeError,
                ValueError,
                TypeError,
            ):
                session.close()


async def _probe_postgres(
    session_factory: sessionmaker[Session] | Callable[[], Session],
    timeout: float,
) -> str:
    try:
        return await asyncio.wait_for(
            anyio.to_thread.run_sync(_probe_postgres_sync, session_factory),
            timeout=timeout,
        )
    except TimeoutError:
        return "unavailable"


async def _probe_redis(
    request: Request,
    timeout: float,
    override_client: aioredis.Redis | None,
) -> str:
    try:
        client = (
            override_client
            if override_client is not None
            else get_redis_client(request)
        )
        pong = await asyncio.wait_for(client.ping(), timeout=timeout)
        return "ok" if pong else "unavailable"
    except (
        RedisError,
        RateLimiterUnavailableError,
        TimeoutError,
        OSError,
        RuntimeError,
        ValueError,
        TypeError,
    ):
        return "unavailable"


@router.get("/health", status_code=status.HTTP_200_OK)
def liveness() -> dict[str, str]:
    """Return service liveness without touching PostgreSQL or Redis."""
    return {
        "status": "ok",
        "service": "vectorforge",
    }


@router.get(
    "/health/ready",
    status_code=status.HTTP_200_OK,
    response_model=dict[str, object],
    responses={
        status.HTTP_200_OK: {
            "description": "PostgreSQL and Redis are reachable",
            "content": {
                "application/json": {
                    "example": {
                        "status": "ready",
                        "checks": {
                            "postgres": "ok",
                            "redis": "ok",
                        },
                    }
                }
            },
        },
        status.HTTP_503_SERVICE_UNAVAILABLE: {
            "description": "PostgreSQL and/or Redis are unavailable",
            "content": {
                "application/json": {
                    "example": {
                        "status": "not_ready",
                        "checks": {
                            "postgres": "ok",
                            "redis": "unavailable",
                        },
                    }
                }
            },
        },
    },
)
async def readiness(
    request: Request,
    session_factory: Annotated[
        sessionmaker[Session] | Callable[[], Session],
        Depends(get_readiness_session_factory),
    ],
) -> dict[str, object] | JSONResponse:
    """Verify PostgreSQL and Redis connectivity concurrently within bounds."""
    override_provider = request.app.dependency_overrides.get(get_redis_client)
    override_client: aioredis.Redis | None = None
    if callable(override_provider):
        param_count = len(inspect.signature(override_provider).parameters)
        override_client = (
            override_provider(request)
            if param_count == 1
            else override_provider()
        )
    timeout = get_readiness_timeout_seconds()

    postgres_status, redis_status = await asyncio.gather(
        _probe_postgres(session_factory, timeout),
        _probe_redis(request, timeout, override_client),
    )

    if postgres_status == "ok" and redis_status == "ok":
        return {
            "status": "ready",
            "checks": {
                "postgres": "ok",
                "redis": "ok",
            },
        }

    return JSONResponse(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        content={
            "status": "not_ready",
            "checks": {
                "postgres": postgres_status,
                "redis": redis_status,
            },
        },
    )
