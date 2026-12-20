import time

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.core.database_monitor import instrument_engine
from app.core.exceptions import StorageError
from app.core.metrics import create_metrics
from app.core.vector import Vector
from app.database.session import create_db_engine, create_session_factory
from app.services.search_service import VectorSearchService
from app.storage.repository import VectorRepository
from tests.isolation import get_validated_test_database_url


def test_pooled_connections_apply_and_retain_configured_timeouts(monkeypatch):
    test_db_url = get_validated_test_database_url("TEST_DATABASE_URL")
    monkeypatch.setenv("VECTORFORGE_DB_STATEMENT_TIMEOUT_MS", "17000")
    monkeypatch.setenv(
        "VECTORFORGE_DB_IDLE_IN_TRANSACTION_TIMEOUT_MS", "41000"
    )

    engine = create_db_engine(test_db_url, pool_size=1, max_overflow=0)
    try:
        with engine.connect() as conn:
            stmt_t = conn.execute(text("SHOW statement_timeout")).scalar_one()
            idle_t = conn.execute(
                text("SHOW idle_in_transaction_session_timeout")
            ).scalar_one()
            assert stmt_t == "17s"
            assert idle_t == "41s"
            conn.rollback()

        # Reused pooled connection after rollback and commit retains options
        with engine.connect() as conn2:
            assert conn2.execute(text("SHOW statement_timeout")).scalar_one() == "17s"
            assert (
                conn2.execute(
                    text("SHOW idle_in_transaction_session_timeout")
                ).scalar_one()
                == "41s"
            )
            conn2.commit()

        with engine.connect() as conn3:
            assert conn3.execute(text("SHOW statement_timeout")).scalar_one() == "17s"
            assert (
                conn3.execute(
                    text("SHOW idle_in_transaction_session_timeout")
                ).scalar_one()
                == "41s"
            )
    finally:
        engine.dispose()


def test_statement_timeout_aborts_long_query_and_search_surfaces_storage_error(
    pg_tenant,
):
    test_db_url = get_validated_test_database_url("TEST_DATABASE_URL")
    engine = create_db_engine(
        test_db_url,
        pool_size=1,
        max_overflow=0,
        pool_timeout=2.0,
        statement_timeout_ms=100,
        idle_in_transaction_timeout_ms=5000,
    )
    metrics = create_metrics()
    instrument_engine(engine, metrics)
    session_factory = create_session_factory(engine)

    try:
        # 1. Direct long query exceeds 100ms statement_timeout on test DB
        with engine.connect() as conn:
            with pytest.raises(DBAPIError):
                conn.execute(text("SELECT pg_sleep(0.5)"))
            conn.rollback()

        assert engine.pool.checkedout() == 0

        # Pool remains completely healthy after timeout rollback
        with engine.connect() as healthy_conn:
            assert healthy_conn.execute(text("SELECT 1")).scalar_one() == 1

        with session_factory() as seed_session:
            repo = VectorRepository(seed_session, tenant_id=pg_tenant.id)
            repo.create_collection("timeout_col", 2)
            repo.add_vector("timeout_col", Vector("v1", (1.0, 0.0)))

        # 2. VectorSearchService surfaces timeout DBAPIError as StorageError
        class _SlowRepo(VectorRepository):
            def search_vectors(
                self,
                collection_name: str,
                query,
                *,
                k: int = 5,
                metric: str = "cosine",
                collection=None,
            ):
                self._session.execute(text("SELECT pg_sleep(0.5)"))
                return super().search_vectors(
                    collection_name,
                    query,
                    k=k,
                    metric=metric,
                    collection=collection,
                )

        svc = VectorSearchService(
            session_factory,
            repository_factory=lambda s, tid: _SlowRepo(
                s, tenant_id=tid, autocommit=False
            ),
            metrics=metrics,
        )
        with pytest.raises(StorageError):
            svc.search(
                "timeout_col",
                [1.0, 0.0],
                k=1,
                metric="cosine",
                tenant_id=pg_tenant.id,
            )

        assert engine.pool.checkedout() == 0
    finally:
        engine.dispose()


def test_idle_in_transaction_timeout_terminates_stalled_test_transaction():
    test_db_url = get_validated_test_database_url("TEST_DATABASE_URL")
    engine = create_db_engine(
        test_db_url,
        pool_size=1,
        max_overflow=0,
        pool_timeout=2.0,
        statement_timeout_ms=5000,
        idle_in_transaction_timeout_ms=120,
    )
    try:
        conn = engine.connect()
        try:
            conn.execute(text("BEGIN"))
            time.sleep(0.25)
            with pytest.raises(DBAPIError):
                conn.execute(text("SELECT 1"))
        finally:
            conn.close()

        assert engine.pool.checkedout() == 0
        with engine.connect() as fresh_conn:
            assert fresh_conn.execute(text("SELECT 1")).scalar_one() == 1
    finally:
        engine.dispose()
