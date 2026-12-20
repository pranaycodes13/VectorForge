import asyncio
import uuid
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from alembic.config import Config
from fastapi import FastAPI
from fastapi.testclient import TestClient
from prometheus_client import CollectorRegistry
from sqlalchemy import Engine, event, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from alembic import command
from app.api.dependencies import (
    get_auth_session_factory,
    get_db,
    get_vector_search_service,
)
from app.core.database_monitor import instrument_engine
from app.core.metrics import HttpMetrics, create_metrics
from app.core.vector import Vector
from app.database.session import create_db_engine, create_session_factory
from app.services.rate_limit_service import RateLimitConfig
from app.services.search_service import VectorSearchService
from app.storage.repository import VectorRepository
from scripts.bootstrap_tenant import bootstrap_tenant
from tests.isolation import get_validated_test_database_url

_BACKEND_DIR = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module", autouse=True)
def migrated_pg_rel_schema() -> None:
    """Ensure PostgreSQL test database is migrated to Alembic head."""
    test_db_url = get_validated_test_database_url("TEST_DATABASE_URL")
    alembic_cfg = Config(str(_BACKEND_DIR / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(_BACKEND_DIR / "alembic"))
    alembic_cfg.set_main_option("sqlalchemy.url", test_db_url)
    command.upgrade(alembic_cfg, "head")


@pytest.fixture(autouse=True)
def clean_rel_tables() -> None:
    """Truncate PostgreSQL test tables between connection-reliability tests."""
    eng = create_db_engine(
        get_validated_test_database_url("TEST_DATABASE_URL"),
        pool_size=1,
        max_overflow=0,
    )
    try:
        with eng.begin() as connection:
            connection.execute(
                text(
                    "TRUNCATE TABLE vectors, collections, api_keys, tenants CASCADE"
                )
            )
    finally:
        eng.dispose()


def _wire_engine_app(
    isolated_app_factory,
    engine: Engine,
    session_factory: sessionmaker[Session],
    *,
    rate_limit_config: RateLimitConfig | None = None,
    metrics: HttpMetrics | None = None,
    search_repo_factory=None,
) -> tuple[FastAPI, HttpMetrics]:
    target_metrics = metrics or create_metrics(CollectorRegistry())
    instrument_engine(engine, target_metrics)
    application = isolated_app_factory(
        metrics=target_metrics,
        rate_limit_config=rate_limit_config,
    )

    def _override_get_db() -> Iterator[Session]:
        session = session_factory()
        try:
            yield session
        finally:
            session.close()

    application.dependency_overrides[get_db] = _override_get_db
    application.dependency_overrides[get_auth_session_factory] = lambda: (
        session_factory
    )
    application.dependency_overrides[get_vector_search_service] = lambda: (
        VectorSearchService(
            session_factory,
            repository_factory=search_repo_factory,
            metrics=target_metrics,
        )
    )
    return application, target_metrics


def test_single_connection_pool_completes_search_and_releases_auth_before_search(
    isolated_app_factory,
):
    test_db_url = get_validated_test_database_url("TEST_DATABASE_URL")
    # pool_size=1, max_overflow=0 would hang/timeout if auth and search ever
    # held connections concurrently.
    engine = create_db_engine(
        test_db_url,
        pool_size=1,
        max_overflow=0,
        pool_timeout=2.0,
    )
    session_factory = create_session_factory(engine)
    metrics = create_metrics(CollectorRegistry())

    tenant, issued = bootstrap_tenant(
        f"single-conn-{uuid.uuid4().hex[:8]}",
        "single-key",
        session_factory=session_factory,
    )
    with session_factory() as seed_session:
        repo = VectorRepository(seed_session, tenant_id=tenant.id)
        repo.create_collection("docs", 2)
        repo.add_vectors(
            "docs",
            [
                Vector("v1", (1.0, 0.0), {"idx": 1}),
                Vector("v2", (0.0, 1.0), {"idx": 2}),
            ],
        )

    checkedout_before_search: list[int] = []
    search_isolation: list[str] = []

    class _PoolSpyRepo(VectorRepository):
        def get_collection(self, name: str):
            # Exactly one connection (search's own connection) is checked out.
            checkedout_before_search.append(engine.pool.checkedout())
            search_isolation.append(
                self._session.execute(
                    text("SHOW transaction_isolation")
                ).scalar_one()
            )
            return super().get_collection(name)

    application, metrics = _wire_engine_app(
        isolated_app_factory,
        engine,
        session_factory,
        metrics=metrics,
        search_repo_factory=lambda s, tid: _PoolSpyRepo(
            s, tenant_id=tid, autocommit=False
        ),
    )

    events: list[tuple[str, int]] = []

    @event.listens_for(engine, "checkout")
    def _on_co(*_args) -> None:
        events.append(("checkout", engine.pool.checkedout()))

    @event.listens_for(engine, "checkin")
    def _on_ci(*_args) -> None:
        events.append(("checkin", engine.pool.checkedout()))

    try:
        events.clear()
        with TestClient(application) as client:
            resp = client.post(
                "/collections/docs/search",
                json={"query": [1.0, 0.0], "k": 1, "metric": "cosine"},
                headers={"Authorization": f"Bearer {issued.full_key}"},
            )
            assert resp.status_code == 200
            assert resp.json()["results"][0]["vector_id"] == "v1"

        # Two sequential checkouts occurred (auth then search), never overlapping
        assert [name for name, _ in events] == [
            "checkout",
            "checkin",
            "checkout",
            "checkin",
        ]
        assert checkedout_before_search == [1]
        assert search_isolation == ["repeatable read"]
        assert engine.pool.checkedout() == 0
        assert (
            metrics.registry.get_sample_value("vectorforge_postgres_pool_size")
            == 1.0
        )
        assert (
            metrics.registry.get_sample_value(
                "vectorforge_postgres_pool_checked_out"
            )
            == 0.0
        )
        assert (
            metrics.registry.get_sample_value(
                "vectorforge_postgres_pool_checked_in"
            )
            == 1.0
        )
    finally:
        application.dependency_overrides.clear()
        engine.dispose()


def test_six_concurrent_searches_succeed_under_six_connection_pool(
    isolated_app_factory,
):
    test_db_url = get_validated_test_database_url("TEST_DATABASE_URL")
    engine = create_db_engine(
        test_db_url,
        pool_size=6,
        max_overflow=0,
        pool_timeout=5.0,
    )
    session_factory = create_session_factory(engine)
    metrics = create_metrics(CollectorRegistry())

    tenant, issued = bootstrap_tenant(
        f"conc6-{uuid.uuid4().hex[:8]}",
        "conc6-key",
        session_factory=session_factory,
    )
    with session_factory() as seed_session:
        repo = VectorRepository(seed_session, tenant_id=tenant.id)
        repo.create_collection("conc_docs", 2)
        repo.add_vectors(
            "conc_docs",
            [
                Vector("a", (1.0, 0.0), {"rank": 1}),
                Vector("b", (0.7, 0.7), {"rank": 2}),
                Vector("c", (0.0, 1.0), {"rank": 3}),
            ],
        )

    rl_cfg = RateLimitConfig(
        tenant_capacity=200,
        tenant_refill_rate=50.0,
        api_key_capacity=200,
        api_key_refill_rate=50.0,
        tenant_search_capacity=200,
        tenant_search_refill_rate=50.0,
        api_key_search_capacity=200,
        api_key_search_refill_rate=50.0,
    )
    application, metrics = _wire_engine_app(
        isolated_app_factory,
        engine,
        session_factory,
        rate_limit_config=rl_cfg,
        metrics=metrics,
    )
    auth_headers = {"Authorization": f"Bearer {issued.full_key}"}

    async def _run_six() -> list[httpx.Response]:
        transport = httpx.ASGITransport(app=application)
        async with (
            application.router.lifespan_context(application),
            httpx.AsyncClient(
                transport=transport, base_url="http://testserver"
            ) as async_client,
        ):
            tasks = [
                async_client.post(
                    "/collections/conc_docs/search",
                    json={"query": [1.0, 0.0], "k": 2, "metric": "cosine"},
                    headers=auth_headers,
                )
                for _ in range(6)
            ]
            return await asyncio.gather(*tasks)

    try:
        responses = asyncio.run(_run_six())
        assert [r.status_code for r in responses] == [200] * 6
        for r in responses:
            assert [item["vector_id"] for item in r.json()["results"]] == [
                "a",
                "b",
            ]
        assert engine.pool.checkedout() == 0
        assert (
            metrics.registry.get_sample_value("vectorforge_postgres_pool_size")
            == 6.0
        )
        assert (
            metrics.registry.get_sample_value(
                "vectorforge_postgres_pool_checked_out"
            )
            == 0.0
        )
        assert (
            metrics.registry.get_sample_value(
                "vectorforge_search_vectors_scanned_total",
                {"metric": "cosine"},
            )
            == 18.0
        )
    finally:
        application.dependency_overrides.clear()
        engine.dispose()


def test_failure_cleanup_overflow_metrics_and_tenant_isolation(
    isolated_app_factory,
):
    test_db_url = get_validated_test_database_url("TEST_DATABASE_URL")
    engine = create_db_engine(
        test_db_url,
        pool_size=1,
        max_overflow=2,
        pool_timeout=2.0,
    )
    session_factory = create_session_factory(engine)
    metrics = create_metrics(CollectorRegistry())

    tenant_a, issued_a = bootstrap_tenant(
        f"iso-a-{uuid.uuid4().hex[:8]}",
        "key-a",
        session_factory=session_factory,
    )
    _tenant_b, issued_b = bootstrap_tenant(
        f"iso-b-{uuid.uuid4().hex[:8]}",
        "key-b",
        session_factory=session_factory,
    )
    with session_factory() as seed_session:
        VectorRepository(seed_session, tenant_id=tenant_a.id).create_collection(
            "private_col", 2
        )
        VectorRepository(seed_session, tenant_id=tenant_a.id).add_vector(
            "private_col", Vector("va", (1.0, 0.0), {"owner": "A"})
        )

    # Verify repeated app creation & engine instrumentation do not duplicate listeners
    for _ in range(4):
        app_i, _ = _wire_engine_app(
            isolated_app_factory,
            engine,
            session_factory,
            metrics=metrics,
        )
        app_i.dependency_overrides.clear()
    checkout_listeners_before = len(engine.pool.dispatch.checkout)

    application, metrics = _wire_engine_app(
        isolated_app_factory,
        engine,
        session_factory,
        metrics=metrics,
    )
    assert len(engine.pool.dispatch.checkout) == checkout_listeners_before

    try:
        # Overflow metric tracks temporary connection when > pool_size held
        with engine.connect(), engine.connect():
            assert (
                metrics.registry.get_sample_value(
                    "vectorforge_postgres_pool_checked_out"
                )
                == 2.0
            )
            assert (
                metrics.registry.get_sample_value(
                    "vectorforge_postgres_pool_overflow"
                )
                == 1.0
            )
        assert (
            metrics.registry.get_sample_value(
                "vectorforge_postgres_pool_checked_out"
            )
            == 0.0
        )

        with TestClient(application) as client:
            # Tenant A searches its own collection -> 200
            ok = client.post(
                "/collections/private_col/search",
                json={"query": [1.0, 0.0], "k": 1},
                headers={"Authorization": f"Bearer {issued_a.full_key}"},
            )
            assert ok.status_code == 200
            assert ok.json()["results"][0]["metadata"] == {"owner": "A"}

            # Tenant B cannot access Tenant A's collection -> 404
            cross = client.post(
                "/collections/private_col/search",
                json={"query": [1.0, 0.0], "k": 1},
                headers={"Authorization": f"Bearer {issued_b.full_key}"},
            )
            assert cross.status_code == 404

            # Validation mismatch during search returns 422 and cleans pool
            mismatch = client.post(
                "/collections/private_col/search",
                json={"query": [1.0, 0.0, 0.0], "k": 1},
                headers={"Authorization": f"Bearer {issued_a.full_key}"},
            )
            assert mismatch.status_code == 422

        # Controlled OperationalError inside search returns 500 & cleans pool
        class _FailingSearchRepo(VectorRepository):
            def search_vectors(
                self,
                collection_name: str,
                query,
                *,
                k: int = 5,
                metric: str = "cosine",
                collection=None,
            ):
                raise OperationalError(
                    "SELECT vector_id", {}, Exception("simulated db error")
                )

        application.dependency_overrides[get_vector_search_service] = lambda: (
            VectorSearchService(
                session_factory,
                repository_factory=lambda s, tid: _FailingSearchRepo(
                    s, tenant_id=tid, autocommit=False
                ),
                metrics=metrics,
            )
        )
        with TestClient(application) as client:
            err_resp = client.post(
                "/collections/private_col/search",
                json={"query": [1.0, 0.0], "k": 1},
                headers={"Authorization": f"Bearer {issued_a.full_key}"},
            )
            assert err_resp.status_code == 500

        assert engine.pool.checkedout() == 0
        assert (
            metrics.registry.get_sample_value(
                "vectorforge_postgres_pool_checked_out"
            )
            == 0.0
        )
        assert (
            metrics.registry.get_sample_value(
                "vectorforge_postgres_pool_checked_in"
            )
            == 1.0
        )
    finally:
        application.dependency_overrides.clear()
        engine.dispose()
