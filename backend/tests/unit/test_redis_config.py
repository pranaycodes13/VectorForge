import pytest

import app.core.redis as redis_module
from app.core.exceptions import RateLimiterUnavailableError
from app.core.redis import (
    DEFAULT_READINESS_TIMEOUT_SECONDS,
    DEFAULT_REDIS_URL,
    get_environment,
    get_readiness_timeout_seconds,
    get_redis_url,
    is_local_redis_default_allowed,
)


def _clear_redis_env(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(redis_module, "_PROJECT_ROOT", tmp_path)
    for var in (
        "VECTORFORGE_REDIS_URL",
        "VECTORFORGE_ENVIRONMENT",
        "VECTORFORGE_ALLOW_LOCAL_REDIS_DEFAULT",
        "VECTORFORGE_READINESS_TIMEOUT_SECONDS",
    ):
        monkeypatch.delenv(var, raising=False)


def test_explicit_redis_url_accepted_across_environments(monkeypatch, tmp_path):
    _clear_redis_env(monkeypatch, tmp_path)

    for env in ("local", "development", "test", "staging", "production"):
        monkeypatch.setenv("VECTORFORGE_ENVIRONMENT", env)
        expected = f"rediss://redis.{env}.internal:6380/2"
        monkeypatch.setenv("VECTORFORGE_REDIS_URL", expected)
        assert get_redis_url() == expected


def test_missing_redis_url_rejected_outside_explicit_local_opt_in(
    monkeypatch,
    tmp_path,
):
    _clear_redis_env(monkeypatch, tmp_path)

    # Unset environment + missing URL must not silently infer local mode
    with pytest.raises(RateLimiterUnavailableError):
        get_redis_url()

    # local without opt-in -> rejected
    monkeypatch.setenv("VECTORFORGE_ENVIRONMENT", "local")
    with pytest.raises(RateLimiterUnavailableError):
        get_redis_url()

    # Non-local modes reject missing URL even if opt-in flag is set
    for env in ("development", "test", "staging", "production"):
        monkeypatch.setenv("VECTORFORGE_ENVIRONMENT", env)
        monkeypatch.setenv("VECTORFORGE_ALLOW_LOCAL_REDIS_DEFAULT", "true")
        with pytest.raises(RateLimiterUnavailableError):
            get_redis_url()


def test_local_environment_with_explicit_opt_in_uses_default_url(
    monkeypatch,
    tmp_path,
):
    _clear_redis_env(monkeypatch, tmp_path)
    monkeypatch.setenv("VECTORFORGE_ENVIRONMENT", "local")
    monkeypatch.setenv("VECTORFORGE_ALLOW_LOCAL_REDIS_DEFAULT", "true")

    assert is_local_redis_default_allowed() is True
    assert get_redis_url() == DEFAULT_REDIS_URL


def test_invalid_environment_name_and_opt_in_flag_rejected(
    monkeypatch,
    tmp_path,
):
    _clear_redis_env(monkeypatch, tmp_path)
    monkeypatch.setenv("VECTORFORGE_ENVIRONMENT", "prod")
    with pytest.raises(ValueError, match="VECTORFORGE_ENVIRONMENT"):
        get_environment()

    monkeypatch.setenv("VECTORFORGE_ENVIRONMENT", "local")
    monkeypatch.setenv("VECTORFORGE_ALLOW_LOCAL_REDIS_DEFAULT", "yes_please")
    with pytest.raises(ValueError, match="VECTORFORGE_ALLOW_LOCAL_REDIS_DEFAULT"):
        is_local_redis_default_allowed()


def test_invalid_redis_url_credentials_never_appear_in_error_messages(
    monkeypatch,
    tmp_path,
):
    _clear_redis_env(monkeypatch, tmp_path)
    monkeypatch.setenv("VECTORFORGE_ENVIRONMENT", "production")
    monkeypatch.setenv(
        "VECTORFORGE_REDIS_URL",
        "http://admin:SECRET_REDIS_PASSWORD@redis.prod.internal:6380/0",
    )

    with pytest.raises(RateLimiterUnavailableError) as exc_info:
        get_redis_url()

    msg = str(exc_info.value)
    assert "SECRET_REDIS_PASSWORD" not in msg
    assert "redis.prod.internal" not in msg
    assert "http://" not in msg


def test_readiness_timeout_env_parsing_and_validation(monkeypatch, tmp_path):
    _clear_redis_env(monkeypatch, tmp_path)
    assert get_readiness_timeout_seconds() == DEFAULT_READINESS_TIMEOUT_SECONDS

    monkeypatch.setenv("VECTORFORGE_READINESS_TIMEOUT_SECONDS", "3.5")
    assert get_readiness_timeout_seconds() == 3.5

    for bad in ("0", "-1.5", "nan", "inf", "-inf", "abc", ""):
        monkeypatch.setenv("VECTORFORGE_READINESS_TIMEOUT_SECONDS", bad)
        with pytest.raises(
            ValueError, match="VECTORFORGE_READINESS_TIMEOUT_SECONDS"
        ):
            get_readiness_timeout_seconds()
