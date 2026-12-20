import math
import os
from pathlib import Path
from urllib.parse import urlparse

import redis.asyncio as aioredis
from dotenv import load_dotenv

from app.core.exceptions import RateLimiterUnavailableError
from app.core.secrets import resolve_env_or_file_secret

DEFAULT_REDIS_URL = "redis://127.0.0.1:6380/0"
DEFAULT_READINESS_TIMEOUT_SECONDS = 5.0
VALID_ENVIRONMENTS = frozenset(
    {"local", "development", "test", "staging", "production"}
)
_PROJECT_ROOT = Path(__file__).resolve().parents[3]


def _load_project_dotenv() -> None:
    dotenv_path = _PROJECT_ROOT / ".env"
    if dotenv_path.is_file():
        load_dotenv(dotenv_path=dotenv_path, override=False)


def get_environment(
    env_var: str = "VECTORFORGE_ENVIRONMENT",
) -> str | None:
    """Resolve and validate the configured VectorForge runtime environment."""
    _load_project_dotenv()
    raw = os.getenv(env_var)
    if raw is None:
        return None
    normalized = raw.strip().lower()
    if normalized not in VALID_ENVIRONMENTS:
        allowed = ", ".join(sorted(VALID_ENVIRONMENTS))
        raise ValueError(f"{env_var} must be one of: {allowed}")
    return normalized


def is_local_redis_default_allowed(
    env_var: str = "VECTORFORGE_ALLOW_LOCAL_REDIS_DEFAULT",
) -> bool:
    """Return True only when explicit local Redis default opt-in is enabled."""
    _load_project_dotenv()
    raw = os.getenv(env_var)
    if raw is None:
        return False
    normalized = raw.strip().lower()
    if normalized == "true":
        return True
    if normalized in {"false", ""}:
        return False
    raise ValueError(f"{env_var} must be 'true' or 'false'")


def get_readiness_timeout_seconds(
    env_var: str = "VECTORFORGE_READINESS_TIMEOUT_SECONDS",
) -> float:
    """Return the validated bounded timeout for /health/ready checks."""
    _load_project_dotenv()
    raw = os.getenv(env_var)
    if raw is None:
        return DEFAULT_READINESS_TIMEOUT_SECONDS
    try:
        parsed = float(raw.strip())
    except ValueError as exc:
        raise ValueError(
            f"{env_var} must be a positive finite number"
        ) from exc
    if not math.isfinite(parsed) or parsed <= 0.0:
        raise ValueError(f"{env_var} must be a positive finite number")
    return parsed


def _validate_redis_url(redis_url: object) -> str:
    if (
        not isinstance(redis_url, str)
        or not redis_url.strip()
        or redis_url != redis_url.strip()
    ):
        raise RateLimiterUnavailableError(
            "Rate limiting service is unavailable"
        )

    try:
        parsed = urlparse(redis_url)
    except ValueError as exc:
        raise RateLimiterUnavailableError(
            "Rate limiting service is unavailable"
        ) from exc

    if parsed.scheme.lower() not in {"redis", "rediss"} or not parsed.hostname:
        raise RateLimiterUnavailableError(
            "Rate limiting service is unavailable"
        )

    try:
        _ = parsed.port
    except ValueError as exc:
        raise RateLimiterUnavailableError(
            "Rate limiting service is unavailable"
        ) from exc

    return redis_url


def get_redis_url(env_var: str = "VECTORFORGE_REDIS_URL") -> str:
    """Resolve the VectorForge Redis URL from env or '<env_var>_FILE'."""
    _load_project_dotenv()
    environment = get_environment()
    allow_local_default = is_local_redis_default_allowed()

    redis_url = resolve_env_or_file_secret(
        env_var,
        f"{env_var}_FILE",
        error_cls=RateLimiterUnavailableError,
    )
    if redis_url is not None:
        return _validate_redis_url(redis_url)

    if environment == "local" and allow_local_default:
        return DEFAULT_REDIS_URL

    raise RateLimiterUnavailableError("Rate limiting service is unavailable")


def create_redis_client(
    redis_url: str | None = None,
    *,
    max_connections: int = 50,
    socket_timeout: float = 2.0,
    socket_connect_timeout: float = 2.0,
) -> aioredis.Redis:
    """Create a pooled async Redis client without eagerly opening sockets."""
    url = (
        _validate_redis_url(redis_url)
        if redis_url is not None
        else get_redis_url()
    )
    return aioredis.from_url(
        url,
        decode_responses=True,
        max_connections=max_connections,
        socket_timeout=socket_timeout,
        socket_connect_timeout=socket_connect_timeout,
    )


async def close_redis_client(client: aioredis.Redis | None) -> None:
    """Close an async Redis client and its underlying connection pool."""
    if client is not None:
        await client.aclose()
