import asyncio
import json
import logging
import signal
import threading

from fastapi.testclient import TestClient
from prometheus_client import CollectorRegistry

from app.core.logging import VECTORFORGE_LOGGER_NAME, configure_logging
from app.core.metrics import create_metrics
from app.core.shutdown_diagnostics import (
    SHUTDOWN_DIAGNOSTICS_ENV_VAR,
    collect_thread_inventory,
    is_shutdown_diagnostics_enabled,
    log_shutdown_phase,
    register_shutdown_diagnostics,
)
from app.main import create_app
from app.services.resource_monitor import ResourceMonitor


def test_shutdown_diagnostics_disabled_by_default(monkeypatch) -> None:
    monkeypatch.delenv(SHUTDOWN_DIAGNOSTICS_ENV_VAR, raising=False)
    assert is_shutdown_diagnostics_enabled() is False

    monkeypatch.setenv(SHUTDOWN_DIAGNOSTICS_ENV_VAR, "false")
    assert is_shutdown_diagnostics_enabled() is False

    monkeypatch.setenv(SHUTDOWN_DIAGNOSTICS_ENV_VAR, " true ")
    assert is_shutdown_diagnostics_enabled() is True


def test_collect_thread_inventory_and_phase_logging_respects_flag(
    monkeypatch,
    caplog,
) -> None:
    configure_logging()
    monkeypatch.delenv(SHUTDOWN_DIAGNOSTICS_ENV_VAR, raising=False)
    with caplog.at_level(logging.INFO, logger=VECTORFORGE_LOGGER_NAME):
        log_shutdown_phase("disabled_check", include_threads=True)
    assert not [
        r for r in caplog.records if "lifecycle.diag.disabled_check" in r.message
    ]

    caplog.clear()
    monkeypatch.setenv(SHUTDOWN_DIAGNOSTICS_ENV_VAR, "true")
    with caplog.at_level(logging.INFO, logger=VECTORFORGE_LOGGER_NAME):
        log_shutdown_phase("enabled_check", include_threads=True)

    matching = [
        r for r in caplog.records if r.message == "lifecycle.diag.enabled_check"
    ]
    assert len(matching) == 1
    rec = matching[0]
    assert isinstance(getattr(rec, "elapsed_ms", None), float)
    assert isinstance(getattr(rec, "threads", None), list)
    assert any(t["is_main_thread"] for t in collect_thread_inventory())


def test_register_shutdown_diagnostics_is_idempotent_and_preserves_sigterm(
    monkeypatch,
) -> None:
    monkeypatch.setenv(SHUTDOWN_DIAGNOSTICS_ENV_VAR, "true")
    sigterm_before = signal.getsignal(signal.SIGTERM)
    register_shutdown_diagnostics()
    register_shutdown_diagnostics()
    assert signal.getsignal(signal.SIGTERM) is sigterm_before


def test_resource_monitor_stop_is_idempotent() -> None:
    async def _exercise() -> None:
        class _DummyRedis:
            async def info(self) -> dict[str, int]:
                return {"used_memory": 100, "connected_clients": 1, "total_commands_processed": 1}

        monitor = ResourceMonitor(
            redis_provider=lambda: _DummyRedis(),  # type: ignore[arg-type, return-value]
            engine_provider=lambda: None,
            metrics=create_metrics(CollectorRegistry()),
            interval_seconds=0.05,
        )
        monitor.start()
        assert monitor.is_running is True
        await asyncio.sleep(0.02)
        await monitor.stop()
        assert monitor.is_running is False
        await monitor.stop()
        assert monitor.is_running is False

    asyncio.run(_exercise())


def test_repeated_lifespan_cycles_leave_no_leaked_threads(
    monkeypatch,
    caplog,
) -> None:
    monkeypatch.setenv(SHUTDOWN_DIAGNOSTICS_ENV_VAR, "true")
    monkeypatch.setenv("VECTORFORGE_ENVIRONMENT", "local")
    monkeypatch.setenv("VECTORFORGE_ALLOW_LOCAL_REDIS_DEFAULT", "false")
    monkeypatch.setenv("VECTORFORGE_REDIS_URL", "redis://127.0.0.1:6380/1")
    monkeypatch.setenv(
        "VECTORFORGE_PREAUTH_IP_HASH_SECRET",
        "unit_test_shutdown_secret_with_at_least_32_bytes_001",
    )

    baseline_non_daemon = {
        t.ident
        for t in threading.enumerate()
        if not t.daemon and t is not threading.main_thread()
    }

    configure_logging()
    for cycle in range(3):
        caplog.clear()
        app = create_app(
            metrics=create_metrics(CollectorRegistry()),
            monitor_interval_seconds=0.05,
            rate_limit_key_prefix=f"vftest_diag_{cycle}",
        )
        with (
            caplog.at_level(logging.INFO, logger=VECTORFORGE_LOGGER_NAME),
            TestClient(app) as client,
        ):
            res = client.get("/health")
            assert res.status_code == 200
            assert json.loads(res.text)["status"] == "ok"

        assert app.state.resource_monitor is None
        assert app.state.redis is None
        phases = {
            getattr(r, "phase", None)
            for r in caplog.records
            if getattr(r, "phase", None) is not None
        }
        assert {
            "lifespan_startup",
            "shutdown_started",
            "resource_monitor_shutdown_started",
            "resource_monitor_shutdown_completed",
            "redis_shutdown_completed",
            "postgres_disposal_completed",
            "lifespan_shutdown_completed",
        }.issubset(phases)

        remaining = {
            t.ident
            for t in threading.enumerate()
            if not t.daemon and t is not threading.main_thread()
        }
        assert remaining == baseline_non_daemon
