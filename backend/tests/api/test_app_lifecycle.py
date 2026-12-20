import asyncio
import io
import json
import logging

import pytest
from fastapi.testclient import TestClient
from prometheus_client import CollectorRegistry
from redis.exceptions import RedisError
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

import app.main as main_module
from app.core.logging import VECTORFORGE_LOGGER_NAME, configure_logging
from app.core.metrics import create_metrics
from app.database.session import create_db_engine
from tests.isolation import get_validated_test_database_url


class _FakeEngine:
    def __init__(self, *, fail_dispose: bool = False) -> None:
        self.dispose_calls = 0
        self.fail_dispose = fail_dispose

    def dispose(self) -> None:
        self.dispose_calls += 1
        if self.fail_dispose:
            raise SQLAlchemyError(
                "postgresql+psycopg://u:SECRET_PG_PW@db:5435/vectorforge"
            )


class _FakeMonitor:
    def __init__(
        self,
        *,
        fail_start: bool = False,
        fail_stop: bool = False,
    ) -> None:
        self.started = False
        self.stopped = False
        self.fail_start = fail_start
        self.fail_stop = fail_stop

    def start(self) -> None:
        if self.fail_start:
            raise RuntimeError("monitor start failed")
        self.started = True

    async def stop(self) -> None:
        self.stopped = True
        if self.fail_stop:
            raise RuntimeError("monitor stop secret=SECRET_MON_PW")


class _FakeRedis:
    def __init__(self, *, fail_close: bool = False) -> None:
        self.closed = False
        self.fail_close = fail_close

    async def info(self) -> dict[str, int]:
        return {}

    async def ping(self) -> bool:
        return True

    async def aclose(self) -> None:
        self.closed = True
        if self.fail_close:
            raise RedisError("redis://user:SECRET_REDIS_PW@redis:6380/0")


def test_lifespan_normal_lifecycle_uses_isolated_redis_and_disposes_engine(
    isolated_app_factory,
    test_redis_url: str,
    monkeypatch,
):
    test_db_url = get_validated_test_database_url("TEST_DATABASE_URL")
    engine = create_db_engine(test_db_url, pool_size=1, max_overflow=0)
    fake_cache_clear = 0

    def _get_engine():
        return engine

    _get_engine.cache_info = lambda: type("CI", (), {"currsize": 1})()  # type: ignore[attr-defined]
    _get_engine.cache_clear = lambda: None  # type: ignore[attr-defined]

    def _clear_sf():
        nonlocal fake_cache_clear
        fake_cache_clear += 1

    _clear_sf.cache_clear = _clear_sf  # type: ignore[attr-defined]

    monkeypatch.setattr(main_module, "get_default_engine", _get_engine)
    monkeypatch.setattr(main_module, "get_default_session_factory", _clear_sf)

    # Repeated app creation must not start monitor tasks prematurely.
    apps = [isolated_app_factory() for _ in range(3)]
    assert all(a.state.resource_monitor is None for a in apps)

    application = isolated_app_factory(
        metrics=create_metrics(CollectorRegistry()),
        monitor_interval_seconds=0.05,
    )

    try:
        with TestClient(application) as client:
            assert application.state.redis is not None
            assert (
                application.state.redis.connection_pool.connection_kwargs["db"]
                == 1
            )
            monitor = application.state.resource_monitor
            assert monitor is not None
            assert monitor.is_running is True
            with engine.connect() as conn:
                assert conn.execute(text("SELECT 1")).scalar_one() == 1
            assert client.get("/health").status_code == 200

        assert application.state.resource_monitor is None
        assert application.state.redis is None
        assert monitor.is_running is False
        assert fake_cache_clear == 1
    finally:
        engine.dispose()


def test_shutdown_runs_safely_when_postgres_engine_never_initialized(
    isolated_app_factory,
    monkeypatch,
):
    def fail_if_created(*_args, **_kwargs):
        raise AssertionError("Lazy PostgreSQL engine must not be created on shutdown")

    class _ZeroEngine:
        @staticmethod
        def cache_info():
            return type("CI", (), {"currsize": 0})()

        def __call__(self):
            return fail_if_created()

    monkeypatch.setattr(main_module, "get_default_engine", _ZeroEngine())
    application = isolated_app_factory(
        metrics=create_metrics(CollectorRegistry()),
        monitor_interval_seconds=0.05,
    )

    with TestClient(application) as client:
        assert client.get("/health").status_code == 200

    assert application.state.redis is None
    assert application.state.resource_monitor is None


def test_independent_shutdown_cleanup_isolates_failures_and_redacts_logs(
    isolated_app_factory,
    monkeypatch,
):
    logger = configure_logging()
    buf = io.StringIO()
    handler = next(
        h
        for h in logger.handlers
        if getattr(h, "_vectorforge_json_handler", False)
    )
    assert isinstance(handler, logging.StreamHandler)
    previous = handler.setStream(buf)

    try:
        # 1. Monitor stop failure still closes Redis and disposes Postgres engine
        fake_mon_1 = _FakeMonitor(fail_stop=True)
        fake_redis_1 = _FakeRedis()
        fake_eng_1 = _FakeEngine()

        monkeypatch.setattr(
            main_module, "ResourceMonitor", lambda **_kw: fake_mon_1
        )
        monkeypatch.setattr(
            main_module, "create_redis_client", lambda _url=None: fake_redis_1
        )
        monkeypatch.setattr(
            main_module, "_get_initialized_default_engine", lambda: fake_eng_1
        )
        app1 = isolated_app_factory(metrics=create_metrics(CollectorRegistry()))
        with pytest.raises(RuntimeError, match="monitor stop"), TestClient(app1):
            pass
        assert fake_mon_1.stopped is True
        assert fake_redis_1.closed is True
        assert fake_eng_1.dispose_calls == 1

        # 2. Redis close failure still disposes Postgres engine
        fake_mon_2 = _FakeMonitor()
        fake_redis_2 = _FakeRedis(fail_close=True)
        fake_eng_2 = _FakeEngine()
        monkeypatch.setattr(
            main_module, "ResourceMonitor", lambda **_kw: fake_mon_2
        )
        monkeypatch.setattr(
            main_module, "create_redis_client", lambda _url=None: fake_redis_2
        )
        monkeypatch.setattr(
            main_module, "_get_initialized_default_engine", lambda: fake_eng_2
        )
        app2 = isolated_app_factory(metrics=create_metrics(CollectorRegistry()))
        with pytest.raises(RedisError), TestClient(app2):
            pass
        assert fake_mon_2.stopped is True
        assert fake_redis_2.closed is True
        assert fake_eng_2.dispose_calls == 1

        # 3. DB disposal failure still completes monitor stop & Redis close
        fake_mon_3 = _FakeMonitor()
        fake_redis_3 = _FakeRedis()
        fake_eng_3 = _FakeEngine(fail_dispose=True)
        monkeypatch.setattr(
            main_module, "ResourceMonitor", lambda **_kw: fake_mon_3
        )
        monkeypatch.setattr(
            main_module, "create_redis_client", lambda _url=None: fake_redis_3
        )
        monkeypatch.setattr(
            main_module, "_get_initialized_default_engine", lambda: fake_eng_3
        )
        app3 = isolated_app_factory(metrics=create_metrics(CollectorRegistry()))
        with pytest.raises(SQLAlchemyError), TestClient(app3):
            pass
        assert fake_mon_3.stopped is True
        assert fake_redis_3.closed is True
        assert fake_eng_3.dispose_calls == 1

        # 4. Partial startup failure cleans up Redis and preserves startup error
        fake_mon_4 = _FakeMonitor(fail_start=True)
        fake_redis_4 = _FakeRedis(fail_close=True)
        fake_eng_4 = _FakeEngine(fail_dispose=True)
        monkeypatch.setattr(
            main_module, "ResourceMonitor", lambda **_kw: fake_mon_4
        )
        monkeypatch.setattr(
            main_module, "create_redis_client", lambda _url=None: fake_redis_4
        )
        monkeypatch.setattr(
            main_module, "_get_initialized_default_engine", lambda: fake_eng_4
        )
        app4 = isolated_app_factory(metrics=create_metrics(CollectorRegistry()))
        with pytest.raises(RuntimeError, match="monitor start failed"), TestClient(app4):
            pass
        assert fake_mon_4.stopped is True
        assert fake_redis_4.closed is True
        assert fake_eng_4.dispose_calls == 1
    finally:
        handler.setStream(previous)

    log_lines = [
        json.loads(line)
        for line in buf.getvalue().splitlines()
        if line.strip()
    ]
    lifecycle_events = [
        entry
        for entry in log_lines
        if entry.get("logger") == f"{VECTORFORGE_LOGGER_NAME}.lifecycle"
    ]
    assert lifecycle_events
    raw_logs = buf.getvalue()
    assert "SECRET_MON_PW" not in raw_logs
    assert "SECRET_REDIS_PW" not in raw_logs
    assert "SECRET_PG_PW" not in raw_logs


def test_lifespan_cancels_and_awaits_background_monitor_task(
    isolated_app_factory,
    monkeypatch,
):
    class _SlowStopMonitor:
        def __init__(self, **_kw) -> None:
            self._task: asyncio.Task[None] | None = None
            self.cancelled_cleanly = False

        @property
        def is_running(self) -> bool:
            return self._task is not None and not self._task.done()

        def start(self) -> None:
            async def _sleep() -> None:
                try:
                    await asyncio.sleep(60)
                except asyncio.CancelledError:
                    self.cancelled_cleanly = True
                    raise

            self._task = asyncio.create_task(_sleep())

        async def stop(self) -> None:
            assert self._task is not None
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    monitors: list[_SlowStopMonitor] = []

    def _build_mon(**_kw):
        m = _SlowStopMonitor()
        monitors.append(m)
        return m

    monkeypatch.setattr(main_module, "ResourceMonitor", _build_mon)
    monkeypatch.setattr(
        main_module, "create_redis_client", lambda _url=None: _FakeRedis()
    )
    application = isolated_app_factory(
        metrics=create_metrics(CollectorRegistry()),
    )
    with TestClient(application):
        assert len(monitors) == 1
        assert monitors[0].is_running is True

    assert monitors[0].is_running is False
    assert monitors[0].cancelled_cleanly is True
