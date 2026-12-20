import asyncio
import contextlib
import math
import os
import time
from collections.abc import Callable

import psutil
import redis.asyncio as aioredis
from redis.exceptions import RedisError
from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError

from app.core.database_monitor import update_pool_gauges
from app.core.logging import get_logger
from app.core.metrics import HttpMetrics, get_default_metrics

DEFAULT_MONITOR_INTERVAL_SECONDS = 15.0

_monitor_logger = get_logger("monitor")


def parse_monitor_interval_from_env(
    env_var: str = "VECTORFORGE_MONITOR_INTERVAL_SECONDS",
) -> float:
    """Resolve and validate the periodic monitoring interval in seconds."""
    raw = os.getenv(env_var)
    if raw is None:
        return DEFAULT_MONITOR_INTERVAL_SECONDS
    try:
        value = float(raw)
    except ValueError as exc:
        raise ValueError(f"{env_var} must be a positive finite number") from exc
    if not math.isfinite(value) or value <= 0.0:
        raise ValueError(f"{env_var} must be a positive finite number")
    return value


class ResourceMonitor:
    """Periodic async collector for Redis, PostgreSQL pool, and process metrics."""

    def __init__(
        self,
        *,
        redis_provider: Callable[[], aioredis.Redis | None],
        engine_provider: Callable[[], Engine | None],
        metrics: HttpMetrics | None = None,
        interval_seconds: float = DEFAULT_MONITOR_INTERVAL_SECONDS,
        process: psutil.Process | None = None,
    ) -> None:
        if (
            isinstance(interval_seconds, bool)
            or not isinstance(interval_seconds, (int, float))
            or not math.isfinite(float(interval_seconds))
            or float(interval_seconds) <= 0.0
        ):
            raise ValueError(
                "interval_seconds must be a positive finite number"
            )
        self._redis_provider = redis_provider
        self._engine_provider = engine_provider
        self._metrics = metrics or get_default_metrics()
        self._interval = float(interval_seconds)
        self._process = process or psutil.Process()
        self._task: asyncio.Task[None] | None = None

        # Prime cpu_percent baseline safely without blocking the event loop.
        with contextlib.suppress(Exception):
            self._process.cpu_percent(interval=None)

    @property
    def is_running(self) -> bool:
        """Return True when the background monitor loop is active."""
        return self._task is not None and not self._task.done()

    def collect_process_metrics(self) -> None:
        """Sample process RSS memory and CPU utilization safely."""
        try:
            mem_info = self._process.memory_info()
            rss = float(mem_info.rss)
            cpu = float(self._process.cpu_percent(interval=None))
            if math.isfinite(rss) and rss >= 0.0:
                self._metrics.process_resident_memory_bytes.set(rss)
            if math.isfinite(cpu) and cpu >= 0.0:
                self._metrics.process_cpu_percent.set(cpu)
        except (psutil.Error, OSError, RuntimeError, ValueError) as exc:
            _monitor_logger.warning(
                "resource_monitor.process_sample_failed",
                extra={
                    "event": "resource_monitor.process_sample_failed",
                    "error_type": type(exc).__name__,
                },
            )

    def collect_postgres_pool_metrics(self) -> None:
        """Refresh SQLAlchemy pool gauges if the engine is initialized."""
        try:
            engine = self._engine_provider()
            if engine is not None:
                update_pool_gauges(engine, self._metrics)
        except (
            SQLAlchemyError,
            AttributeError,
            RuntimeError,
            TypeError,
            ValueError,
        ) as exc:
            _monitor_logger.warning(
                "resource_monitor.postgres_pool_sample_failed",
                extra={
                    "event": "resource_monitor.postgres_pool_sample_failed",
                    "error_type": type(exc).__name__,
                },
            )

    async def collect_redis_metrics(self) -> None:
        """Poll Redis INFO asynchronously and update Redis resource gauges."""
        redis_client = self._redis_provider()
        if redis_client is None:
            self._metrics.redis_up.set(0.0)
            return

        start = time.perf_counter()
        try:
            info = await redis_client.info()
        except (RedisError, OSError, ValueError) as exc:
            duration = max(0.0, time.perf_counter() - start)
            self._metrics.redis_command_duration_seconds.labels(
                command="info"
            ).observe(duration)
            self._metrics.redis_command_errors_total.labels(
                command="info"
            ).inc()
            self._metrics.redis_up.set(0.0)
            _monitor_logger.warning(
                "resource_monitor.redis_unavailable",
                extra={
                    "event": "resource_monitor.redis_unavailable",
                    "error_type": type(exc).__name__,
                },
            )
            return

        duration = max(0.0, time.perf_counter() - start)
        self._metrics.redis_command_duration_seconds.labels(
            command="info"
        ).observe(duration)
        self._metrics.redis_up.set(1.0)
        self._metrics.redis_memory_used_bytes.set(
            float(info.get("used_memory", 0))
        )
        self._metrics.redis_connected_clients.set(
            float(info.get("connected_clients", 0))
        )
        self._metrics.redis_commands_processed_total.set(
            float(info.get("total_commands_processed", 0))
        )

    async def collect_once(self) -> None:
        """Execute one complete non-blocking monitoring sample cycle."""
        self.collect_process_metrics()
        self.collect_postgres_pool_metrics()
        await self.collect_redis_metrics()

    async def _run_loop(self) -> None:
        try:
            while True:
                await self.collect_once()
                await asyncio.sleep(self._interval)
        except asyncio.CancelledError:
            return

    def start(self) -> None:
        """Start the periodic monitoring task idempotently."""
        if self.is_running:
            return
        self._task = asyncio.create_task(
            self._run_loop(),
            name="vectorforge-resource-monitor",
        )

    async def stop(self) -> None:
        """Cancel and await the periodic monitoring task cleanly."""
        if self._task is None:
            return
        task = self._task
        self._task = None
        if not task.done():
            task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
