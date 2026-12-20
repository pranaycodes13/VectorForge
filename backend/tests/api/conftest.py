from collections.abc import Callable, Iterator

import pytest
import redis.asyncio as aioredis
from fastapi import FastAPI

from app.services.pre_auth_rate_limit_service import PreAuthRateLimitService
from app.services.rate_limit_service import DEFAULT_KEY_PREFIX, RateLimitService
from tests.isolation import (
    assert_safe_runtime_redis_target,
    cleanup_redis_prefix,
    create_isolated_test_app,
    generate_test_redis_prefix,
    get_validated_test_database_url,
    get_validated_test_redis_url,
)


@pytest.fixture(scope="session", autouse=True)
def verified_test_environment() -> tuple[str, str]:
    """Fail fast before API tests run if DB or Redis test targets are unsafe."""
    db_url = get_validated_test_database_url()
    redis_url = get_validated_test_redis_url()
    return db_url, redis_url


@pytest.fixture(scope="session", autouse=True)
def block_unsafe_redis_in_api_tests() -> Iterator[None]:
    """Enforce runtime isolation against dev Redis DB 0 and default 'vf' prefix."""
    orig_from_url = aioredis.from_url
    orig_rl_init = RateLimitService.__init__
    orig_preauth_init = PreAuthRateLimitService.__init__

    def _guarded_from_url(url: str, *args: object, **kwargs: object):
        assert_safe_runtime_redis_target(url)
        return orig_from_url(url, *args, **kwargs)

    def _guarded_rl_init(
        self: RateLimitService,
        redis_client: aioredis.Redis,
        *args: object,
        **kwargs: object,
    ) -> None:
        key_prefix = kwargs.get("key_prefix", DEFAULT_KEY_PREFIX)
        if isinstance(redis_client, aioredis.Redis) and key_prefix == "vf":
            raise RuntimeError(
                "API tests must not use default 'vf' Redis key prefix"
            )
        orig_rl_init(self, redis_client, *args, **kwargs)  # type: ignore[misc]

    def _guarded_preauth_init(
        self: PreAuthRateLimitService,
        redis_client: aioredis.Redis,
        *args: object,
        **kwargs: object,
    ) -> None:
        key_prefix = kwargs.get("key_prefix", DEFAULT_KEY_PREFIX)
        if isinstance(redis_client, aioredis.Redis) and key_prefix == "vf":
            raise RuntimeError(
                "API tests must not use default 'vf' Redis key prefix"
            )
        orig_preauth_init(self, redis_client, *args, **kwargs)  # type: ignore[misc]

    aioredis.from_url = _guarded_from_url  # type: ignore[assignment]
    RateLimitService.__init__ = _guarded_rl_init  # type: ignore[method-assign]
    PreAuthRateLimitService.__init__ = _guarded_preauth_init  # type: ignore[method-assign]
    try:
        yield
    finally:
        aioredis.from_url = orig_from_url
        RateLimitService.__init__ = orig_rl_init  # type: ignore[method-assign]
        PreAuthRateLimitService.__init__ = orig_preauth_init  # type: ignore[method-assign]


@pytest.fixture(scope="session")
def test_database_url(
    verified_test_environment: tuple[str, str],
) -> str:
    """Validated PostgreSQL test URL."""
    return verified_test_environment[0]


@pytest.fixture(scope="session")
def test_redis_url(
    verified_test_environment: tuple[str, str],
) -> str:
    """Validated isolated Redis test URL."""
    return verified_test_environment[1]


@pytest.fixture
def test_redis_prefix(test_redis_url: str) -> Iterator[str]:
    """Yield a unique per-test Redis prefix and delete only its keys."""
    prefix = generate_test_redis_prefix()
    try:
        yield prefix
    finally:
        cleanup_redis_prefix(test_redis_url, prefix)


@pytest.fixture
def isolated_app_factory(
    test_redis_url: str,
    test_redis_prefix: str,
) -> Callable[..., FastAPI]:
    """Return a FastAPI factory pre-configured with TEST_REDIS_URL and prefix."""

    def _build(**kwargs: object) -> FastAPI:
        redis_override = kwargs.pop("redis_url", test_redis_url)
        prefix_override = kwargs.pop(
            "rate_limit_key_prefix",
            test_redis_prefix,
        )
        return create_isolated_test_app(
            redis_url=redis_override,  # type: ignore[arg-type]
            rate_limit_key_prefix=prefix_override,  # type: ignore[arg-type]
            **kwargs,
        )

    return _build
