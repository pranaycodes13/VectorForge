import re
import time
from weakref import WeakKeyDictionary

from sqlalchemy import Engine, event
from sqlalchemy.engine.interfaces import ExceptionContext

from app.core.metrics import HttpMetrics, get_default_metrics

_LEADING_COMMENT_RE = re.compile(
    r"^(?:\s+|--[^\n]*\n|/\*[\s\S]*?\*/)+",
)
_SQL_OPERATION_MAP = {
    "SELECT": "select",
    "WITH": "select",
    "INSERT": "insert",
    "UPDATE": "update",
    "DELETE": "delete",
}

_MONITORED_ENGINES: WeakKeyDictionary[Engine, dict[str, HttpMetrics]] = (
    WeakKeyDictionary()
)


def classify_sql_operation(statement: object) -> str:
    """Classify a SQL statement into a bounded operation label."""
    if not isinstance(statement, str):
        return "other"

    stripped = _LEADING_COMMENT_RE.sub("", statement).lstrip()
    if not stripped:
        return "other"

    keyword = stripped.split(None, 1)[0].upper()
    return _SQL_OPERATION_MAP.get(keyword, "other")


def update_pool_gauges(
    engine: Engine,
    metrics: HttpMetrics | None = None,
    *,
    checkin_pending: bool = False,
) -> None:
    """Update PostgreSQL pool gauges from SQLAlchemy pool state without SQL."""
    if not isinstance(engine, Engine):
        return
    target_metrics = metrics or get_default_metrics()
    pool = engine.pool

    size_fn = getattr(pool, "size", None)
    checkedout_fn = getattr(pool, "checkedout", None)
    checkedin_fn = getattr(pool, "checkedin", None)
    overflow_fn = getattr(pool, "overflow", None)

    size = float(size_fn()) if callable(size_fn) else 0.0
    checked_out = float(checkedout_fn()) if callable(checkedout_fn) else 0.0
    checked_in = float(checkedin_fn()) if callable(checkedin_fn) else 0.0
    overflow = float(overflow_fn()) if callable(overflow_fn) else 0.0

    # SQLAlchemy fires pool 'checkin' immediately before _return_conn().
    if checkin_pending and checked_out > 0.0:
        checked_out = max(0.0, checked_out - 1.0)
        if checked_in < size:
            checked_in += 1.0
        else:
            overflow -= 1.0

    target_metrics.postgres_pool_size.set(size)
    target_metrics.postgres_pool_checked_out.set(checked_out)
    target_metrics.postgres_pool_checked_in.set(checked_in)
    target_metrics.postgres_pool_overflow.set(overflow)


def is_engine_instrumented(engine: Engine) -> bool:
    """Return True when SQLAlchemy monitoring listeners are installed."""
    if not isinstance(engine, Engine):
        return False
    return engine in _MONITORED_ENGINES


def instrument_engine(
    engine: Engine,
    metrics: HttpMetrics | None = None,
) -> None:
    """Attach SQLAlchemy pool and SQL execution listeners once per engine."""
    if not isinstance(engine, Engine):
        return
    target_metrics = metrics or get_default_metrics()

    existing_state = _MONITORED_ENGINES.get(engine)
    if existing_state is not None:
        existing_state["metrics"] = target_metrics
        update_pool_gauges(engine, target_metrics)
        return

    state: dict[str, HttpMetrics] = {"metrics": target_metrics}
    _MONITORED_ENGINES[engine] = state

    @event.listens_for(engine, "checkout")
    def _on_checkout(
        _dbapi_connection: object,
        _connection_record: object,
        _connection_proxy: object,
    ) -> None:
        active_metrics = state["metrics"]
        active_metrics.postgres_connection_checkouts_total.inc()
        update_pool_gauges(engine, active_metrics)

    @event.listens_for(engine, "checkin")
    def _on_checkin(
        _dbapi_connection: object,
        _connection_record: object,
    ) -> None:
        update_pool_gauges(engine, state["metrics"], checkin_pending=True)

    @event.listens_for(engine, "before_cursor_execute")
    def _on_before_cursor_execute(
        _conn: object,
        _cursor: object,
        statement: str,
        _parameters: object,
        context: object,
        _executemany: bool,
    ) -> None:
        if context is not None:
            context._vf_query_start = time.perf_counter()  # type: ignore[attr-defined]
            context._vf_operation = classify_sql_operation(statement)  # type: ignore[attr-defined]

    @event.listens_for(engine, "after_cursor_execute")
    def _on_after_cursor_execute(
        _conn: object,
        _cursor: object,
        statement: str,
        _parameters: object,
        context: object,
        _executemany: bool,
    ) -> None:
        start = getattr(context, "_vf_query_start", None)
        if start is None:
            return
        operation = getattr(
            context,
            "_vf_operation",
            classify_sql_operation(statement),
        )
        duration = max(0.0, time.perf_counter() - float(start))
        state["metrics"].postgres_query_duration_seconds.labels(
            operation=operation
        ).observe(duration)

    @event.listens_for(engine, "handle_error")
    def _on_handle_error(exception_context: ExceptionContext) -> None:
        active_metrics = state["metrics"]
        exec_ctx = exception_context.execution_context
        if exec_ctx is None and exception_context.statement is None:
            active_metrics.postgres_connection_checkout_errors_total.inc()
            update_pool_gauges(engine, active_metrics)
            return

        operation = getattr(
            exec_ctx,
            "_vf_operation",
            classify_sql_operation(exception_context.statement),
        )
        active_metrics.postgres_query_failures_total.labels(
            operation=operation
        ).inc()

        start = getattr(exec_ctx, "_vf_query_start", None)
        if start is not None:
            duration = max(0.0, time.perf_counter() - float(start))
            active_metrics.postgres_query_duration_seconds.labels(
                operation=operation
            ).observe(duration)

    update_pool_gauges(engine, target_metrics)
