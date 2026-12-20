from collections.abc import Iterator

import pytest
import redis.asyncio as aioredis
from fastapi import FastAPI
from fastapi.testclient import TestClient
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy import event, text
from sqlalchemy.exc import OperationalError

import app.database.session as session_module
from app.api.dependencies import (
    DbSession,
    get_db,
    get_readiness_session_factory,
    get_redis_client,
)
from app.core.exceptions import RateLimiterUnavailableError, StorageError
from app.database.session import (
    create_db_engine,
    create_session_factory,
)
from app.main import app, create_app
from tests.isolation import (
    create_test_redis_client,
    get_validated_test_database_url,
)


class _ScalarValue:
    def __init__(self, value: object) -> None:
        self._value = value

    def scalar_one(self) -> object:
        return self._value


class _SpySession:
    def __init__(
        self,
        *,
        scalar: object = 1,
        exc: Exception | None = None,
        delay_seconds: float = 0.0,
    ) -> None:
        self._scalar = scalar
        self._exc = exc
        self._delay_seconds = delay_seconds
        self.executed_sql: list[str] = []
        self.committed = False
        self.closed = False

    def execute(self, statement):
        if self._delay_seconds > 0.0:
            import time

            time.sleep(self._delay_seconds)
        self.executed_sql.append(str(statement))
        if self._exc is not None:
            raise self._exc
        return _ScalarValue(self._scalar)

    def commit(self) -> None:
        self.committed = True

    def close(self) -> None:
        self.closed = True


class _FakeRedisPing:
    def __init__(
        self,
        *,
        result: object = True,
        exc: Exception | None = None,
        delay_seconds: float = 0.0,
    ) -> None:
        self._result = result
        self._exc = exc
        self._delay_seconds = delay_seconds
        self.ping_calls = 0

    async def ping(self) -> object:
        self.ping_calls += 1
        if self._delay_seconds > 0.0:
            import asyncio

            await asyncio.sleep(self._delay_seconds)
        if self._exc is not None:
            raise self._exc
        return self._result

    async def info(self) -> dict[str, int]:
        return {}

    async def aclose(self) -> None:
        return None


@pytest.fixture
def test_app(isolated_app_factory) -> Iterator[FastAPI]:
    """Provide a fresh isolated FastAPI app and guarantee override cleanup."""
    application = isolated_app_factory()
    try:
        yield application
    finally:
        application.dependency_overrides.clear()


def test_app_creation_does_not_open_database_connections(monkeypatch):
    def fail_if_called():
        raise AssertionError("Database factory should not run on app creation")

    monkeypatch.setattr(
        session_module, "get_default_engine", fail_if_called
    )
    monkeypatch.setattr(
        session_module, "get_default_session_factory", fail_if_called
    )

    created = create_app()
    assert created.title == "VectorForge"
    assert app.title == "VectorForge"


def test_openapi_and_swagger_docs_expose_health_endpoints(test_app: FastAPI):
    with TestClient(test_app) as client:
        openapi_resp = client.get("/openapi.json")
        docs_resp = client.get("/docs")

    assert openapi_resp.status_code == 200
    schema = openapi_resp.json()
    assert schema["info"]["title"] == "VectorForge"
    assert set(schema["paths"].keys()) >= {"/health", "/health/ready"}
    assert "get" in schema["paths"]["/health"]
    assert "get" in schema["paths"]["/health/ready"]

    assert docs_resp.status_code == 200
    assert "Swagger UI" in docs_resp.text


def test_liveness_returns_200_without_database_or_redis_dependency(
    test_app: FastAPI,
    monkeypatch,
):
    def fail_db():
        raise AssertionError("Liveness endpoint must not invoke database")

    test_app.dependency_overrides[get_db] = fail_db
    test_app.dependency_overrides[get_readiness_session_factory] = fail_db
    test_app.state.redis = _FakeRedisPing(
        exc=RedisConnectionError("redis://secret:pw@redis.internal:6380/0 down")
    )
    monkeypatch.delenv("DATABASE_URL", raising=False)

    with TestClient(test_app) as client:
        response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "service": "vectorforge",
    }


def test_readiness_with_real_postgres_and_redis_reuses_pool_and_writes_no_keys(
    test_app: FastAPI,
    test_redis_url: str,
):
    engine = create_db_engine(
        get_validated_test_database_url("TEST_DATABASE_URL"),
        pool_size=1,
        max_overflow=0,
    )
    session_factory = create_session_factory(engine)
    executed_sql: list[str] = []

    def _capture_sql(
        _conn, _cursor, statement, _parameters, _context, _executemany
    ):
        executed_sql.append(statement)

    test_app.dependency_overrides[get_readiness_session_factory] = lambda: (
        session_factory
    )
    event.listen(engine, "before_cursor_execute", _capture_sql)
    try:
        with TestClient(test_app) as client:
            shared_redis = client.app.state.redis
            assert isinstance(shared_redis, aioredis.Redis)
            assert (
                shared_redis.connection_pool.connection_kwargs["db"] == 1
            )
            dbsize_before = client.portal.call(shared_redis.dbsize)  # type: ignore[union-attr]
            response = client.get("/health/ready")
            dbsize_after = client.portal.call(shared_redis.dbsize)  # type: ignore[union-attr]
            assert client.app.state.redis is shared_redis
    finally:
        event.remove(engine, "before_cursor_execute", _capture_sql)
        engine.dispose()

    assert response.status_code == 200
    assert response.json() == {
        "status": "ready",
        "checks": {
            "postgres": "ok",
            "redis": "ok",
        },
    }
    assert executed_sql == ["SELECT 1"]
    assert dbsize_before == dbsize_after


def test_readiness_returns_503_without_leaking_credentials_or_sql(
    test_app: FastAPI,
):
    secret_exc = OperationalError(
        "SELECT 1 FROM secret_table",
        {},
        Exception(
            "postgresql+psycopg://secret_user:super_secret_pw@db.internal:5435/prod"
        ),
    )
    spy_session = _SpySession(exc=secret_exc)
    test_app.dependency_overrides[get_readiness_session_factory] = lambda: (
        lambda: spy_session
    )

    with TestClient(test_app) as client:
        response = client.get("/health/ready")
        liveness = client.get("/health")

    assert liveness.status_code == 200
    assert response.status_code == 503
    assert response.json() == {
        "status": "not_ready",
        "checks": {
            "postgres": "unavailable",
            "redis": "ok",
        },
    }
    body = response.text
    assert "super_secret_pw" not in body
    assert "secret_user" not in body
    assert "postgresql+psycopg" not in body
    assert "secret_table" not in body
    assert "OperationalError" not in body
    assert spy_session.closed is True
    assert spy_session.committed is False


@pytest.mark.parametrize(
    "bad_session_exc",
    [
        {"scalar": 0},
        {"exc": StorageError("pool exhausted")},
    ],
)
def test_readiness_returns_503_on_unexpected_probe_result_or_storage_error(
    test_app: FastAPI,
    bad_session_exc: dict[str, object],
):
    bad_session = _SpySession(**bad_session_exc)  # type: ignore[arg-type]
    test_app.dependency_overrides[get_readiness_session_factory] = lambda: (
        lambda: bad_session
    )

    with TestClient(test_app) as client:
        response = client.get("/health/ready")

    assert response.status_code == 503
    assert response.json() == {
        "status": "not_ready",
        "checks": {
            "postgres": "unavailable",
            "redis": "ok",
        },
    }
    assert bad_session.closed is True
    assert bad_session.committed is False


def test_readiness_matrix_for_redis_outage_both_down_and_bounded_timeouts(
    test_app: FastAPI,
    monkeypatch,
):
    monkeypatch.setenv("VECTORFORGE_READINESS_TIMEOUT_SECONDS", "0.15")

    # 1. Postgres Up, Redis Down -> 503 with both checks reported
    ok_session = _SpySession(scalar=1)
    bad_redis = _FakeRedisPing(
        exc=RedisConnectionError("redis://user:REDIS_SECRET_PW@10.0.0.5:6380/0")
    )
    test_app.dependency_overrides[get_readiness_session_factory] = lambda: (
        lambda: ok_session
    )
    test_app.dependency_overrides[get_redis_client] = lambda: bad_redis
    with TestClient(test_app) as client:
        r_redis_down = client.get("/health/ready")
        assert client.get("/health").status_code == 200

    assert r_redis_down.status_code == 503
    assert r_redis_down.json() == {
        "status": "not_ready",
        "checks": {"postgres": "ok", "redis": "unavailable"},
    }
    assert "REDIS_SECRET_PW" not in r_redis_down.text
    assert "10.0.0.5" not in r_redis_down.text
    assert bad_redis.ping_calls == 1
    assert ok_session.closed is True

    # 2. Postgres Down AND Redis Down -> 503 reports BOTH unavailable
    down_session = _SpySession(exc=OperationalError("SELECT 1", {}, Exception("down")))
    down_redis = _FakeRedisPing(
        exc=RateLimiterUnavailableError("Rate limiting service is unavailable")
    )
    test_app.dependency_overrides[get_readiness_session_factory] = lambda: (
        lambda: down_session
    )
    test_app.dependency_overrides[get_redis_client] = lambda: down_redis
    with TestClient(test_app) as client:
        r_both_down = client.get("/health/ready")
        assert client.get("/health").status_code == 200

    assert r_both_down.status_code == 503
    assert r_both_down.json() == {
        "status": "not_ready",
        "checks": {"postgres": "unavailable", "redis": "unavailable"},
    }
    assert down_session.closed is True

    # 3. Postgres Slow (> readiness timeout), Redis Up -> bounded 503
    slow_session = _SpySession(scalar=1, delay_seconds=0.4)
    good_redis = _FakeRedisPing(result=True)
    test_app.dependency_overrides[get_readiness_session_factory] = lambda: (
        lambda: slow_session
    )
    test_app.dependency_overrides[get_redis_client] = lambda: good_redis
    with TestClient(test_app) as client:
        r_pg_slow = client.get("/health/ready")

    assert r_pg_slow.status_code == 503
    assert r_pg_slow.json() == {
        "status": "not_ready",
        "checks": {"postgres": "unavailable", "redis": "ok"},
    }

    # 4. Postgres Up, Redis Slow (> readiness timeout) -> bounded 503
    fast_session = _SpySession(scalar=1)
    slow_redis = _FakeRedisPing(result=True, delay_seconds=0.4)
    test_app.dependency_overrides[get_readiness_session_factory] = lambda: (
        lambda: fast_session
    )
    test_app.dependency_overrides[get_redis_client] = lambda: slow_redis
    with TestClient(test_app) as client:
        r_redis_slow = client.get("/health/ready")

    assert r_redis_slow.status_code == 503
    assert r_redis_slow.json() == {
        "status": "not_ready",
        "checks": {"postgres": "ok", "redis": "unavailable"},
    }
    assert fast_session.closed is True


def test_readiness_is_public_and_not_rate_limited(
    test_app: FastAPI,
    test_redis_url: str,
):
    test_app.dependency_overrides[get_readiness_session_factory] = lambda: (
        lambda: _SpySession(scalar=1)
    )
    live_redis = create_test_redis_client(test_redis_url)
    test_app.dependency_overrides[get_redis_client] = lambda: live_redis

    try:
        with TestClient(test_app) as client:
            for _ in range(5):
                resp = client.get("/health/ready")
                assert resp.status_code == 200
                assert "X-RateLimit-Limit" not in resp.headers
                assert "WWW-Authenticate" not in resp.headers
    finally:
        assert live_redis.connection_pool is not None


def test_get_db_lifecycle_closes_without_autocommit_on_success_and_error(
    test_app: FastAPI,
    monkeypatch,
):
    created_sessions: list[_SpySession] = []
    factory_calls = 0

    def fake_factory():
        nonlocal factory_calls
        factory_calls += 1
        session = _SpySession(scalar=1)
        created_sessions.append(session)
        return session

    monkeypatch.setattr(
        session_module,
        "get_default_session_factory",
        lambda: fake_factory,
    )

    with TestClient(test_app) as client:
        ok_resp = client.get("/health/ready")

    assert ok_resp.status_code == 200
    assert factory_calls == 1
    assert len(created_sessions) == 1
    assert created_sessions[0].closed is True
    assert created_sessions[0].committed is False

    # Verify exception path through get_db closes session without committing.
    @test_app.get("/_test_error")
    def _raise_with_db(session: DbSession):
        session.execute(text("SELECT 1"))
        raise RuntimeError("boom")

    with TestClient(test_app, raise_server_exceptions=False) as client:
        err_resp = client.get("/_test_error")

    assert err_resp.status_code == 500
    assert factory_calls == 2
    assert len(created_sessions) == 2
    assert created_sessions[1].closed is True
    assert created_sessions[1].committed is False


def test_default_engine_and_session_factory_are_reused_without_duplicates(
    monkeypatch,
):
    session_module.get_default_session_factory.cache_clear()
    session_module.get_default_engine.cache_clear()
    engine_calls = 0
    fake_engine = object()

    def fake_create_engine():
        nonlocal engine_calls
        engine_calls += 1
        return fake_engine

    monkeypatch.setattr(session_module, "create_db_engine", fake_create_engine)
    monkeypatch.setattr(
        session_module,
        "create_session_factory",
        lambda eng: ("factory", eng),
    )
    try:
        assert session_module.get_default_engine() is fake_engine
        assert session_module.get_default_engine() is fake_engine
        assert session_module.get_default_session_factory() == (
            "factory",
            fake_engine,
        )
        assert session_module.get_default_session_factory() == (
            "factory",
            fake_engine,
        )
        assert engine_calls == 1
    finally:
        session_module.get_default_session_factory.cache_clear()
        session_module.get_default_engine.cache_clear()
