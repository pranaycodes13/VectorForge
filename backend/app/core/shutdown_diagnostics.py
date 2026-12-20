import atexit
import faulthandler
import os
import signal
import sys
import threading
import time
from datetime import UTC, datetime

from app.core.logging import get_logger

SHUTDOWN_DIAGNOSTICS_ENV_VAR = "VECTORFORGE_SHUTDOWN_DIAGNOSTICS"

_diag_logger = get_logger("lifecycle.diag")
_registered_lock = threading.Lock()
_diagnostics_registered = False
_process_start_monotonic = time.monotonic()


def is_shutdown_diagnostics_enabled() -> bool:
    """Return True only when opt-in shutdown diagnostics are explicitly enabled."""
    return os.getenv(SHUTDOWN_DIAGNOSTICS_ENV_VAR, "").strip().lower() == "true"


def _classify_thread_hint(name: str, *, is_main: bool) -> str:
    if is_main:
        return "python_main"
    lowered = name.lower()
    if "anyio" in lowered:
        return "anyio_worker_pool"
    if "threadpoolexecutor" in lowered or "asyncio" in lowered:
        return "executor_pool"
    return "background_or_library"


def collect_thread_inventory() -> list[dict[str, object]]:
    """Return a non-secret snapshot of live Python threads."""
    main_thread = threading.main_thread()
    items: list[dict[str, object]] = []
    for thread in threading.enumerate():
        is_main = thread is main_thread
        items.append(
            {
                "name": thread.name,
                "ident": thread.ident,
                "daemon": thread.daemon,
                "is_alive": thread.is_alive(),
                "is_main_thread": is_main,
                "ownership_hint": _classify_thread_hint(
                    thread.name, is_main=is_main
                ),
            }
        )
    return items


def log_shutdown_phase(
    phase: str,
    *,
    since_monotonic: float | None = None,
    include_threads: bool = False,
) -> float:
    """Log one shutdown diagnostic phase with UTC time, elapsed ms, and optional threads."""
    now_mono = time.monotonic()
    if not is_shutdown_diagnostics_enabled():
        return now_mono

    baseline = (
        since_monotonic
        if since_monotonic is not None
        else _process_start_monotonic
    )
    extra: dict[str, object] = {
        "event": f"lifecycle.diag.{phase}",
        "phase": phase,
        "utc_timestamp": datetime.now(UTC).isoformat(),
        "elapsed_ms": round((now_mono - baseline) * 1000.0, 2),
    }
    if include_threads:
        threads = collect_thread_inventory()
        extra["thread_count"] = len(threads)
        extra["threads"] = threads
        extra["non_daemon_non_main_threads"] = [
            t
            for t in threads
            if not t["daemon"] and not t["is_main_thread"]
        ]
    _diag_logger.info(f"lifecycle.diag.{phase}", extra=extra)
    return now_mono


def _on_atexit() -> None:
    log_shutdown_phase(
        "atexit_entered",
        since_monotonic=_process_start_monotonic,
        include_threads=True,
    )


def register_shutdown_diagnostics() -> None:
    """Register SIGUSR1 stack dumping and atexit inventory when opted in."""
    if not is_shutdown_diagnostics_enabled():
        return

    global _diagnostics_registered
    with _registered_lock:
        if _diagnostics_registered:
            return
        _diagnostics_registered = True

    sigusr1_registered = False
    existing_sigterm = None
    existing_sigusr1 = None

    if threading.current_thread() is threading.main_thread():
        existing_sigterm = str(signal.getsignal(signal.SIGTERM))
        if hasattr(signal, "SIGUSR1"):
            existing_sigusr1_handler = signal.getsignal(signal.SIGUSR1)
            existing_sigusr1 = str(existing_sigusr1_handler)
            should_chain = callable(existing_sigusr1_handler)
            faulthandler.register(
                signal.SIGUSR1,
                file=sys.stderr,
                all_threads=True,
                chain=should_chain,
            )
            sigusr1_registered = True

    atexit.register(_on_atexit)
    _diag_logger.info(
        "lifecycle.diag.registered",
        extra={
            "event": "lifecycle.diag.registered",
            "utc_timestamp": datetime.now(UTC).isoformat(),
            "sigusr1_registered": sigusr1_registered,
            "existing_sigterm": existing_sigterm,
            "existing_sigusr1": existing_sigusr1,
        },
    )
