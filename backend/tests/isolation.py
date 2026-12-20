import asyncio
import os
import re
import secrets
import uuid
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import urlparse

import redis.asyncio as aioredis
from dotenv import load_dotenv
from fastapi import FastAPI
from redis.exceptions import ResponseError
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError

from app.core.redis import DEFAULT_REDIS_URL, create_redis_client
from app.main import create_app

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_RUN_ID = secrets.token_hex(4)
_VALID_PREFIX_RE = re.compile(r"^vftest_[A-Za-z0-9_-]{1,25}$")
_DB_INDEX_RE = re.compile(r"^[0-9]+$")
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1", "0.0.0.0"})
_FORBIDDEN_TEST_DB_NAMES = frozenset(
    {"vectorforge", "agentflow", "asciidoc", "postgres", "template0", "template1"}
)
_FORBIDDEN_LOOPBACK_PG_PORTS = frozenset({5433, 5434})
_VECTORFORGE_DEV_PG_PORT = 5435
_VECTORFORGE_DEV_REDIS_PORT = 6380
_AGENTFLOW_REDIS_PORT = 6379

_GENERATED_PREFIXES: list[str] = []


def _load_project_dotenv() -> None:
    dotenv_path = _PROJECT_ROOT / ".env"
    if dotenv_path.is_file():
        load_dotenv(dotenv_path=dotenv_path, override=False)


def _normalize_host(host: str | None) -> str:
    if not host:
        return ""
    lowered = host.strip().lower()
    if lowered in _LOOPBACK_HOSTS:
        return "127.0.0.1"
    return lowered


def _parse_redis_endpoint(
    raw_url: str,
    *,
    require_explicit_db: bool,
    label: str,
) -> tuple[str, str, int, int]:
    try:
        parsed = urlparse(raw_url)
    except ValueError as exc:
        raise ValueError(f"{label} is not a valid Redis URL") from exc

    scheme = parsed.scheme.lower()
    if scheme not in {"redis", "rediss"}:
        raise ValueError(f"{label} must use the 'redis://' or 'rediss://' scheme")

    hostname = parsed.hostname
    if not hostname:
        raise ValueError(f"{label} must include a hostname")

    try:
        port = parsed.port if parsed.port is not None else 6379
    except ValueError as exc:
        raise ValueError(f"{label} contains an invalid port") from exc

    path = parsed.path or ""
    raw_db = path.lstrip("/")
    if not path or "/" in raw_db or not _DB_INDEX_RE.fullmatch(raw_db):
        if require_explicit_db:
            raise ValueError(
                f"{label} must specify an explicit integer Redis database index"
            )
        db_index = 0
    else:
        db_index = int(raw_db)

    return scheme, hostname.lower(), port, db_index


def validate_test_redis_url(
    redis_url: object,
    *,
    dev_redis_url: object | None = None,
) -> str:
    """Validate that a test Redis URL is isolated from dev/shared Redis."""
    if (
        not isinstance(redis_url, str)
        or not redis_url
        or redis_url != redis_url.strip()
    ):
        raise ValueError("TEST_REDIS_URL must be a non-empty Redis URL string")

    scheme, hostname, port, db_index = _parse_redis_endpoint(
        redis_url,
        require_explicit_db=True,
        label="TEST_REDIS_URL",
    )
    norm_host = _normalize_host(hostname)

    if "agentflow" in hostname or (
        port == _AGENTFLOW_REDIS_PORT and norm_host == "127.0.0.1"
    ):
        raise ValueError(
            "TEST_REDIS_URL cannot target forbidden shared AgentFlow Redis"
        )

    is_vf_redis = (
        port == _VECTORFORGE_DEV_REDIS_PORT or "vectorforge" in hostname
    )
    if is_vf_redis and db_index == 0:
        raise ValueError(
            "TEST_REDIS_URL cannot use Redis DB 0 on the VectorForge Redis instance"
        )

    if isinstance(dev_redis_url, str) and dev_redis_url.strip():
        dev_scheme, dev_hostname, dev_port, dev_db = _parse_redis_endpoint(
            dev_redis_url.strip(),
            require_explicit_db=False,
            label="Development Redis URL",
        )
        if (
            scheme == dev_scheme
            and norm_host == _normalize_host(dev_hostname)
            and port == dev_port
            and db_index == dev_db
        ):
            raise ValueError(
                "TEST_REDIS_URL must not match the development Redis URL"
            )

    return redis_url


def get_validated_test_redis_url(env_var: str = "TEST_REDIS_URL") -> str:
    """Resolve and validate TEST_REDIS_URL without any fallback to dev Redis."""
    _load_project_dotenv()
    raw_url = os.getenv(env_var)
    if not isinstance(raw_url, str) or not raw_url.strip():
        raise RuntimeError(
            f"{env_var} must be explicitly configured for Redis-dependent tests"
        )

    dev_url = os.getenv("VECTORFORGE_REDIS_URL") or DEFAULT_REDIS_URL
    return validate_test_redis_url(raw_url, dev_redis_url=dev_url)


def validate_test_database_url(
    database_url: object,
    *,
    dev_database_url: object | None = None,
) -> str:
    """Validate that TEST_DATABASE_URL targets a dedicated test database."""
    if (
        not isinstance(database_url, str)
        or not database_url
        or database_url != database_url.strip()
    ):
        raise ValueError(
            "TEST_DATABASE_URL must be a non-empty PostgreSQL URL string"
        )

    if not database_url.startswith("postgresql+psycopg://"):
        raise ValueError(
            "TEST_DATABASE_URL must use the 'postgresql+psycopg://' driver"
        )

    try:
        parsed = make_url(database_url)
    except (SQLAlchemyError, ValueError) as exc:
        raise ValueError("TEST_DATABASE_URL is not a valid database URL") from exc

    db_name = (parsed.database or "").strip()
    if not db_name:
        raise ValueError("TEST_DATABASE_URL must specify a database name")

    norm_host = _normalize_host(parsed.host)
    port = parsed.port if parsed.port is not None else 5432
    if norm_host == "127.0.0.1" and port in _FORBIDDEN_LOOPBACK_PG_PORTS:
        raise ValueError(
            "TEST_DATABASE_URL cannot target AgentFlow or AsciiDoc PostgreSQL"
        )

    lowered_db = db_name.lower()
    if lowered_db in _FORBIDDEN_TEST_DB_NAMES:
        raise ValueError(
            f"TEST_DATABASE_URL cannot target non-test database '{db_name}'"
        )

    is_named_test_db = (
        lowered_db == "vectorforge_test"
        or lowered_db.endswith("_test")
        or lowered_db.startswith("test_")
        or "test" in lowered_db.split("_")
    )
    if not is_named_test_db:
        raise ValueError(
            "TEST_DATABASE_URL must target an explicitly named test database"
        )

    if isinstance(dev_database_url, str) and dev_database_url.strip():
        try:
            dev_parsed = make_url(dev_database_url.strip())
        except (SQLAlchemyError, ValueError):
            dev_parsed = None
        if dev_parsed is not None:
            dev_port = dev_parsed.port if dev_parsed.port is not None else 5432
            if (
                norm_host == _normalize_host(dev_parsed.host)
                and port == dev_port
                and lowered_db == (dev_parsed.database or "").strip().lower()
            ):
                raise ValueError(
                    "TEST_DATABASE_URL must not match DATABASE_URL"
                )

    return database_url


def get_validated_test_database_url(
    env_var: str = "TEST_DATABASE_URL",
) -> str:
    """Resolve and validate TEST_DATABASE_URL without falling back to dev DB."""
    _load_project_dotenv()
    raw_url = os.getenv(env_var)
    if not isinstance(raw_url, str) or not raw_url.strip():
        raise RuntimeError(
            f"{env_var} must be explicitly configured for database tests"
        )

    dev_url = os.getenv("DATABASE_URL")
    return validate_test_database_url(raw_url, dev_database_url=dev_url)


def validate_test_redis_prefix(prefix: object) -> str:
    """Ensure a test Redis prefix is strictly an isolated per-test namespace."""
    if not isinstance(prefix, str) or not _VALID_PREFIX_RE.fullmatch(prefix):
        raise ValueError(
            "Test Redis key prefix must match '^vftest_[A-Za-z0-9_-]{1,25}$'"
        )
    return prefix


def generate_test_redis_prefix() -> str:
    """Generate a collision-free Redis key prefix for a single test."""
    prefix = f"vftest_{_RUN_ID}_{uuid.uuid4().hex[:8]}"
    validate_test_redis_prefix(prefix)
    _GENERATED_PREFIXES.append(prefix)
    return prefix


def get_generated_test_prefixes() -> tuple[str, ...]:
    """Return all unique Redis test prefixes generated in this process."""
    return tuple(_GENERATED_PREFIXES)


def assert_safe_runtime_redis_target(redis_url: object) -> None:
    """Block runtime Redis client creation targeting dev DB 0 or AgentFlow."""
    if not isinstance(redis_url, str) or not redis_url.strip():
        raise RuntimeError(
            "Tests must not instantiate a Redis client without an explicit URL"
        )
    _, hostname, port, db_index = _parse_redis_endpoint(
        redis_url.strip(),
        require_explicit_db=False,
        label="Redis client URL",
    )
    norm_host = _normalize_host(hostname)
    if "agentflow" in hostname or (
        port == _AGENTFLOW_REDIS_PORT and norm_host == "127.0.0.1"
    ):
        raise RuntimeError(
            "Blocked test connection to forbidden shared AgentFlow Redis"
        )
    if (
        port == _VECTORFORGE_DEV_REDIS_PORT or "vectorforge" in hostname
    ) and db_index == 0:
        raise RuntimeError(
            "Blocked test connection to development Redis DB 0"
        )


def create_test_redis_client(
    redis_url: str | None = None,
    *,
    max_connections: int = 50,
    socket_timeout: float = 2.0,
    socket_connect_timeout: float = 2.0,
) -> aioredis.Redis:
    """Create a validated Redis client strictly bound to the test Redis DB."""
    if redis_url is None:
        target_url = get_validated_test_redis_url()
    else:
        dev_url = os.getenv("VECTORFORGE_REDIS_URL") or DEFAULT_REDIS_URL
        target_url = validate_test_redis_url(redis_url, dev_redis_url=dev_url)
    return create_redis_client(
        target_url,
        max_connections=max_connections,
        socket_timeout=socket_timeout,
        socket_connect_timeout=socket_connect_timeout,
    )


def create_isolated_test_app(
    *,
    redis_url: str | None = None,
    rate_limit_key_prefix: str | None = None,
    **kwargs: object,
) -> FastAPI:
    """Build a FastAPI app configured with TEST_REDIS_URL and isolated prefix."""
    if redis_url is None:
        target_url = get_validated_test_redis_url()
    else:
        dev_url = os.getenv("VECTORFORGE_REDIS_URL") or DEFAULT_REDIS_URL
        target_url = validate_test_redis_url(redis_url, dev_redis_url=dev_url)

    prefix = validate_test_redis_prefix(
        rate_limit_key_prefix
        if rate_limit_key_prefix is not None
        else generate_test_redis_prefix()
    )
    return create_app(
        redis_url=target_url,
        rate_limit_key_prefix=prefix,
        **kwargs,  # type: ignore[arg-type]
    )


async def async_cleanup_redis_prefix(redis_url: str, prefix: str) -> int:
    """Safely delete only Redis keys belonging to a single unique test prefix."""
    dev_url = os.getenv("VECTORFORGE_REDIS_URL") or DEFAULT_REDIS_URL
    validated_url = validate_test_redis_url(redis_url, dev_redis_url=dev_url)
    validated_prefix = validate_test_redis_prefix(prefix)

    client = create_redis_client(validated_url)
    deleted = 0
    batch: list[str] = []

    async def _flush_batch(keys: list[str]) -> int:
        if not keys:
            return 0
        try:
            return int(await client.unlink(*keys))
        except ResponseError:
            return int(await client.delete(*keys))

    try:
        async for key in client.scan_iter(
            match=f"{validated_prefix}:*",
            count=200,
        ):
            batch.append(key)
            if len(batch) >= 200:
                deleted += await _flush_batch(batch)
                batch.clear()
        if batch:
            deleted += await _flush_batch(batch)
    finally:
        await client.aclose()

    return deleted


def cleanup_redis_prefix(redis_url: str, prefix: str) -> int:
    """Synchronously delete only Redis keys owned by a single test prefix."""
    return asyncio.run(async_cleanup_redis_prefix(redis_url, prefix))


def tracked_prefix_scope(redis_url: str) -> Iterator[str]:
    """Yield a unique per-test Redis prefix and delete only its keys on exit."""
    prefix = generate_test_redis_prefix()
    try:
        yield prefix
    finally:
        cleanup_redis_prefix(redis_url, prefix)
