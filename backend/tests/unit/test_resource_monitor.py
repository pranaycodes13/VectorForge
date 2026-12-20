import asyncio
import json
import logging
import math
from types import SimpleNamespace

import pytest
from prometheus_client import CollectorRegistry
from redis.exceptions import ConnectionError as RedisConnectionError

from app.core.logging import JsonLogFormatter
from app.core.metrics import create_metrics
from app.main import create_app
from app.services.resource_monitor import (
    DEFAULT_MONITOR_INTERVAL_SECONDS,
    ResourceMonitor,
    parse_monitor_interval_from_env,
)


def test_monitor_interval_env_parsing_and_validation(monkeypatch):
    monkeypatch.delenv("VECTORFORGE_MONITOR_INTERVAL_SECONDS", raising=False)
    assert parse_monitor_interval_from_env() == DEFAULT_MONITOR_INTERVAL_SECONDS

    monkeypatch.setenv("VECTORFORGE_MONITOR_INTERVAL_SECONDS", "5.5")
    assert parse_monitor_interval_from_env() == 5.5

    for bad in ("0", "-2", "not-a-number", "nan", "inf"):
        monkeypatch.setenv("VECTORFORGE_MONITOR_INTERVAL_SECONDS", bad)
        with pytest.raises(ValueError, match="positive finite number"):
            parse_monitor_interval_from_env()


def test_create_app_does_not_start_monitor_loop():
    application = create_app(metrics=create_metrics(CollectorRegistry()))
    assert getattr(application.state, "resource_monitor", None) is None


def test_process_metrics_cross_platform_and_failure_resilience(caplog):
    metrics = create_metrics(CollectorRegistry())
    monitor = ResourceMonitor(
        redis_provider=lambda: None,
        engine_provider=lambda: None,
        metrics=metrics,
    )
    monitor.collect_process_metrics()

    rss = metrics.registry.get_sample_value(
        "vectorforge_process_resident_memory_bytes"
    )
    cpu = metrics.registry.get_sample_value("vectorforge_process_cpu_percent")
    assert rss is not None and rss > 0.0
    assert cpu is not None and math.isfinite(cpu) and cpu >= 0.0

    # Sampling exception must not crash FastAPI / monitor
    class _BrokenProcess:
        def cpu_percent(self, **_kwargs):
            raise RuntimeError("psutil error")

        def memory_info(self):
            raise RuntimeError("psutil memory error")

    broken_monitor = ResourceMonitor(
        redis_provider=lambda: None,
        engine_provider=lambda: None,
        metrics=metrics,
        process=_BrokenProcess(),  # type: ignore[arg-type]
    )
    with caplog.at_level(logging.WARNING, logger="vectorforge.monitor"):
        broken_monitor.collect_process_metrics()
    assert any(
        r.message == "resource_monitor.process_sample_failed"
        for r in caplog.records
    )


def test_redis_polling_updates_availability_and_sanitizes_errors(caplog):
    metrics = create_metrics(CollectorRegistry())
    state = {"down": False}

    class _FakeRedis:
        async def info(self):
            if state["down"]:
                raise RedisConnectionError(
                    "redis://default:SECRET_PW@127.0.0.1:6380/0 unreachable"
                )
            return {
                "used_memory": 1048576,
                "connected_clients": 3,
                "total_commands_processed": 42,
            }

    fake_redis = _FakeRedis()
    monitor = ResourceMonitor(
        redis_provider=lambda: fake_redis,  # type: ignore[arg-type]
        engine_provider=lambda: None,
        metrics=metrics,
        interval_seconds=0.05,
    )

    async def _run() -> None:
        await monitor.collect_once()
        assert metrics.registry.get_sample_value("vectorforge_redis_up") == 1.0
        assert (
            metrics.registry.get_sample_value(
                "vectorforge_redis_memory_used_bytes"
            )
            == 1048576.0
        )
        assert (
            metrics.registry.get_sample_value(
                "vectorforge_redis_connected_clients"
            )
            == 3.0
        )
        assert (
            metrics.registry.get_sample_value(
                "vectorforge_redis_commands_processed_total"
            )
            == 42.0
        )

        # Outage marks redis_up=0 and increments info command error counter
        state["down"] = True
        with caplog.at_level(logging.WARNING, logger="vectorforge.monitor"):
            await monitor.collect_once()
        assert metrics.registry.get_sample_value("vectorforge_redis_up") == 0.0
        assert (
            metrics.registry.get_sample_value(
                "vectorforge_redis_command_errors_total", {"command": "info"}
            )
            == 1.0
        )

        # Recovery restores redis_up=1
        state["down"] = False
        await monitor.collect_once()
        assert metrics.registry.get_sample_value("vectorforge_redis_up") == 1.0

    asyncio.run(_run())

    formatter = JsonLogFormatter()
    formatted = [formatter.format(r) for r in caplog.records]
    assert formatted
    for line in formatted:
        parsed = json.loads(line)
        assert parsed["event"] == "resource_monitor.redis_unavailable"
        assert "SECRET_PW" not in line
        assert "redis://" not in line


def test_background_monitor_task_is_idempotent_and_cancels_cleanly(caplog):
    metrics = create_metrics(CollectorRegistry())

    class _FakeRedis:
        async def info(self):
            return SimpleNamespace(get=lambda _k, d=0: d)

    monitor = ResourceMonitor(
        redis_provider=lambda: _FakeRedis(),  # type: ignore[arg-type]
        engine_provider=lambda: None,
        metrics=metrics,
        interval_seconds=0.05,
    )

    async def _lifecycle() -> None:
        monitor.start()
        first_task = monitor._task
        monitor.start()
        assert monitor._task is first_task
        assert monitor.is_running is True
        await asyncio.sleep(0.08)
        with caplog.at_level(logging.ERROR, logger="vectorforge.monitor"):
            await monitor.stop()
        assert monitor.is_running is False
        assert monitor._task is None

    asyncio.run(_lifecycle())
    assert caplog.records == []
