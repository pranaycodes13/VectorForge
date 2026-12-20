import uuid
from types import SimpleNamespace

import pytest
from prometheus_client import CollectorRegistry
from sqlalchemy import create_engine, text
from sqlalchemy.exc import OperationalError, SQLAlchemyError

from app.core.database_monitor import (
    classify_sql_operation,
    instrument_engine,
    is_engine_instrumented,
    update_pool_gauges,
)
from app.core.exceptions import (
    CollectionNotFoundError,
    DimensionMismatchError,
    StorageError,
    UnsupportedMetricError,
    VectorValidationError,
)
from app.core.metrics import create_metrics
from app.core.vector import Vector
from app.database.session import create_db_engine
from app.services.search_service import VectorSearchService
from tests.isolation import get_validated_test_database_url


def test_classify_sql_operation_uses_strict_whitelist():
    assert classify_sql_operation("SELECT 1") == "select"
    assert classify_sql_operation("/* comment */\n-- note\n  select * from x") == "select"
    assert classify_sql_operation("WITH cte AS (SELECT 1) SELECT * FROM cte") == "select"
    assert classify_sql_operation("INSERT INTO collections VALUES (1)") == "insert"
    assert classify_sql_operation("UPDATE tenants SET is_active = false") == "update"
    assert classify_sql_operation("DELETE FROM vectors WHERE id = :id") == "delete"
    assert classify_sql_operation("BEGIN") == "other"
    assert classify_sql_operation("SHOW transaction_isolation") == "other"
    assert classify_sql_operation("") == "other"
    assert classify_sql_operation(None) == "other"


def test_instrument_engine_attaches_once_and_records_pool_and_sql_metrics():
    url = get_validated_test_database_url("TEST_DATABASE_URL")
    engine = create_db_engine(url, pool_size=2, max_overflow=1)
    metrics_1 = create_metrics(CollectorRegistry())
    metrics_2 = create_metrics(CollectorRegistry())

    try:
        assert not is_engine_instrumented(engine)
        instrument_engine(engine, metrics_1)
        assert is_engine_instrumented(engine)
        # Re-instrumenting the same engine updates active holder without adding
        # duplicate SQLAlchemy listeners.
        instrument_engine(engine, metrics_2)

        assert (
            metrics_2.registry.get_sample_value("vectorforge_postgres_pool_size")
            == 2.0
        )

        with engine.connect() as conn:
            assert (
                metrics_2.registry.get_sample_value(
                    "vectorforge_postgres_pool_checked_out"
                )
                == 1.0
            )
            conn.execute(text("SELECT 1")).scalar_one()

        update_pool_gauges(engine, metrics_2)
        assert (
            metrics_2.registry.get_sample_value(
                "vectorforge_postgres_pool_checked_out"
            )
            == 0.0
        )
        assert (
            metrics_2.registry.get_sample_value(
                "vectorforge_postgres_connection_checkouts_total"
            )
            == 1.0
        )
        assert (
            metrics_2.registry.get_sample_value(
                "vectorforge_postgres_query_duration_seconds_count",
                {"operation": "select"},
            )
            == 1.0
        )
        # First metrics instance did not receive duplicate events
        assert (
            metrics_1.registry.get_sample_value(
                "vectorforge_postgres_connection_checkouts_total"
            )
            == 0.0
        )
    finally:
        engine.dispose()


def test_instrument_engine_tracks_query_failures_and_checkout_errors():
    test_url = get_validated_test_database_url("TEST_DATABASE_URL")
    engine = create_db_engine(test_url, pool_size=1, max_overflow=0)
    metrics = create_metrics(CollectorRegistry())
    instrument_engine(engine, metrics)

    try:
        with pytest.raises(SQLAlchemyError), engine.connect() as conn:
            conn.execute(text("SELECT * FROM definitely_missing_table_xyz"))

        assert (
            metrics.registry.get_sample_value(
                "vectorforge_postgres_query_failures_total",
                {"operation": "select"},
            )
            == 1.0
        )
        assert (
            metrics.registry.get_sample_value(
                "vectorforge_postgres_query_duration_seconds_count",
                {"operation": "select"},
            )
            == 1.0
        )
    finally:
        engine.dispose()

    bad_engine = create_engine(
        "postgresql+psycopg://bad:bad@127.0.0.1:59994/none",
        pool_size=1,
        max_overflow=0,
        pool_timeout=1,
    )
    bad_metrics = create_metrics(CollectorRegistry())
    instrument_engine(bad_engine, bad_metrics)
    try:
        with pytest.raises(OperationalError), bad_engine.connect():
            pass
        assert (
            bad_metrics.registry.get_sample_value(
                "vectorforge_postgres_connection_checkout_errors_total"
            )
            == 1.0
        )
    finally:
        bad_engine.dispose()


def test_instrument_engine_listener_count_stays_constant():
    engine = create_db_engine(
        get_validated_test_database_url("TEST_DATABASE_URL"),
        pool_size=1,
        max_overflow=0,
    )
    try:
        m = create_metrics(CollectorRegistry())
        instrument_engine(engine, m)
        checkout_before = len(engine.pool.dispatch.checkout)
        exec_before = len(engine.dispatch.before_cursor_execute)
        for _ in range(5):
            instrument_engine(engine, m)
        assert checkout_before >= 1
        assert exec_before >= 1
        assert len(engine.pool.dispatch.checkout) == checkout_before
        assert len(engine.dispatch.before_cursor_execute) == exec_before
        last_checkout_fn = list(engine.pool.dispatch.checkout)[-1]
        assert last_checkout_fn.__name__ == "_on_checkout"
        assert is_engine_instrumented(engine) is True
    finally:
        engine.dispose()


def test_search_service_metrics_counts_scans_and_bounded_failures():
    metrics = create_metrics(CollectorRegistry())
    tenant_id = uuid.uuid4()
    vectors = [
        Vector("v1", (1.0, 0.0)),
        Vector("v2", (0.0, 1.0)),
        Vector("v3", (2.0, 0.0)),
    ]

    class _Tx:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    class _FakeSess:
        def begin(self):
            return _Tx()

        def connection(self, **_kwargs):
            return SimpleNamespace()

        def close(self):
            return None

    class _FakeRepo:
        def __init__(self, _sess, _tid):
            pass

        def get_collection(self, name: str):
            if name == "missing":
                return None
            if name == "internal_err":
                raise RuntimeError("unexpected")
            if name == "storage_err":
                raise StorageError("db failure")
            return SimpleNamespace(name=name, dimension=2)

        def iter_vector_values(self, _name: str, *, batch_size: int = 1000):
            return ((v.id, v.values) for v in vectors)

        def get_vectors_by_ids(self, _name: str, ids):
            by_id = {v.id: v for v in vectors}
            return [by_id[i] for i in ids if i in by_id]

    svc = VectorSearchService(
        _FakeSess,
        repository_factory=_FakeRepo,  # type: ignore[arg-type]
        metrics=metrics,
    )

    results = svc.search(
        "docs", [1.0, 0.0], k=2, metric="cosine", tenant_id=tenant_id
    )
    assert len(results) == 2
    assert (
        metrics.registry.get_sample_value(
            "vectorforge_search_vectors_scanned_total",
            {"metric": "cosine"},
        )
        == 3.0
    )
    assert (
        metrics.registry.get_sample_value(
            "vectorforge_search_duration_seconds_count",
            {"metric": "cosine", "outcome": "success"},
        )
        == 1.0
    )

    with pytest.raises(CollectionNotFoundError):
        svc.search("missing", [1.0, 0.0], metric="euclidean", tenant_id=tenant_id)
    with pytest.raises(DimensionMismatchError):
        svc.search("docs", [1.0, 0.0, 0.0], metric="euclidean", tenant_id=tenant_id)
    with pytest.raises(UnsupportedMetricError):
        svc.search("docs", [1.0, 0.0], metric="dot", tenant_id=tenant_id)
    with pytest.raises(VectorValidationError):
        svc.search("docs", [0.0, 0.0], metric="cosine", tenant_id=tenant_id)
    with pytest.raises(StorageError):
        svc.search("storage_err", [1.0, 0.0], metric="manhattan", tenant_id=tenant_id)
    with pytest.raises(RuntimeError):
        svc.search("internal_err", [1.0, 0.0], metric="manhattan", tenant_id=tenant_id)

    assert (
        metrics.registry.get_sample_value(
            "vectorforge_search_failures_total",
            {"reason": "collection_not_found"},
        )
        == 1.0
    )
    assert (
        metrics.registry.get_sample_value(
            "vectorforge_search_failures_total",
            {"reason": "validation"},
        )
        == 3.0
    )
    assert (
        metrics.registry.get_sample_value(
            "vectorforge_search_failures_total",
            {"reason": "storage"},
        )
        == 1.0
    )
    assert (
        metrics.registry.get_sample_value(
            "vectorforge_search_failures_total",
            {"reason": "internal"},
        )
        == 1.0
    )
    # Invalid metric label was bounded to "invalid", never "dot"
    assert (
        metrics.registry.get_sample_value(
            "vectorforge_search_duration_seconds_count",
            {"metric": "invalid", "outcome": "failure"},
        )
        == 1.0
    )
    assert (
        metrics.registry.get_sample_value(
            "vectorforge_search_duration_seconds_count",
            {"metric": "dot", "outcome": "failure"},
        )
        is None
    )
