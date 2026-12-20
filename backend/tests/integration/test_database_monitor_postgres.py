import pytest
from prometheus_client import CollectorRegistry
from sqlalchemy import create_engine, text
from sqlalchemy.exc import OperationalError, SQLAlchemyError

from app.core.database_monitor import (
    instrument_engine,
    is_engine_instrumented,
    update_pool_gauges,
)
from app.core.metrics import create_metrics
from app.database.session import create_db_engine
from tests.isolation import get_validated_test_database_url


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
