import asyncio
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from alembic.config import Config
from fastapi import FastAPI
from fastapi.testclient import TestClient
from prometheus_client import CollectorRegistry
from prometheus_client.parser import text_string_to_metric_families
from sqlalchemy import Engine, event, text
from sqlalchemy.orm import Session, sessionmaker

from alembic import command
from app.api.dependencies import (
    get_auth_session_factory,
    get_db,
    get_redis_client,
    get_vector_search_service,
)
from app.core.database_monitor import instrument_engine
from app.core.metrics import HttpMetrics, create_metrics
from app.database.session import (
    create_db_engine,
    create_session_factory,
)
from app.services.search_service import VectorSearchService
from scripts.bootstrap_tenant import bootstrap_tenant
from tests.isolation import (
    cleanup_redis_prefix,
    create_isolated_test_app,
    create_test_redis_client,
    generate_test_redis_prefix,
    get_validated_test_database_url,
    get_validated_test_redis_url,
)

_BACKEND_DIR = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def pg_res_engine() -> Iterator[Engine]:
    """Create a dedicated instrumented PostgreSQL engine for resource tests."""
    test_db_url = get_validated_test_database_url("TEST_DATABASE_URL")
    alembic_cfg = Config(str(_BACKEND_DIR / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(_BACKEND_DIR / "alembic"))
    alembic_cfg.set_main_option("sqlalchemy.url", test_db_url)
    command.upgrade(alembic_cfg, "head")

    engine = create_db_engine(test_db_url, pool_size=8, max_overflow=8)
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture(scope="module")
def pg_res_session_factory(pg_res_engine: Engine) -> sessionmaker[Session]:
    """Session factory bound to the PostgreSQL test database."""
    return create_session_factory(pg_res_engine)


@pytest.fixture(autouse=True)
def clean_res_tables(pg_res_engine: Engine) -> None:
    """Truncate PostgreSQL tables between resource metrics API tests."""
    with pg_res_engine.begin() as connection:
        connection.execute(
            text("TRUNCATE TABLE vectors, collections, api_keys, tenants CASCADE")
        )


def _wire_monitored_app(
    pg_res_engine: Engine,
    pg_res_session_factory: sessionmaker[Session],
    *,
    redis_url: str | None = None,
    monitor_interval_seconds: float = 0.2,
) -> tuple[FastAPI, HttpMetrics, str]:
    metrics = create_metrics(CollectorRegistry())
    instrument_engine(pg_res_engine, metrics)
    prefix = generate_test_redis_prefix()
    target_redis_url = redis_url or get_validated_test_redis_url()
    application = create_isolated_test_app(
        metrics=metrics,
        redis_url=target_redis_url,
        rate_limit_key_prefix=prefix,
        monitor_interval_seconds=monitor_interval_seconds,
    )

    def _override_get_db() -> Iterator[Session]:
        session = pg_res_session_factory()
        try:
            yield session
        finally:
            session.close()

    application.dependency_overrides[get_db] = _override_get_db
    application.dependency_overrides[get_auth_session_factory] = lambda: (
        pg_res_session_factory
    )
    application.dependency_overrides[get_vector_search_service] = lambda: (
        VectorSearchService(pg_res_session_factory, metrics=metrics)
    )
    return application, metrics, prefix


def _cleanup_redis_prefix(prefix: str) -> None:
    cleanup_redis_prefix(get_validated_test_redis_url(), prefix)


def test_resource_metrics_track_postgres_redis_search_process_and_privacy(
    pg_res_engine: Engine,
    pg_res_session_factory: sessionmaker[Session],
):
    application, metrics, prefix = _wire_monitored_app(
        pg_res_engine,
        pg_res_session_factory,
    )
    sentinel_tenant = "SENTINEL_RES_TENANT_901"
    sentinel_collection = "SENTINEL_RES_COL_902"
    sentinel_vec = "SENTINEL_RES_VEC_903"
    sentinel_meta_k = "SECRET_RES_META_KEY"
    sentinel_meta_v = "SECRET_RES_META_VAL_904"

    tenant, issued = bootstrap_tenant(
        sentinel_tenant, "res-key", session_factory=pg_res_session_factory
    )
    auth_headers = {"Authorization": f"Bearer {issued.full_key}"}

    try:
        with TestClient(application) as client:
            assert (
                client.post(
                    "/collections",
                    json={"name": sentinel_collection, "dimension": 3},
                    headers=auth_headers,
                ).status_code
                == 201
            )
            assert (
                client.post(
                    f"/collections/{sentinel_collection}/vectors/batch",
                    json={
                        "vectors": [
                            {
                                "vector_id": sentinel_vec,
                                "values": [1.0, 0.12345, 0.0],
                                "metadata": {sentinel_meta_k: sentinel_meta_v},
                            },
                            {
                                "vector_id": "v2",
                                "values": [0.0, 1.0, 0.0],
                                "metadata": {},
                            },
                            {
                                "vector_id": "v3",
                                "values": [0.5, 0.5, 0.0],
                                "metadata": {},
                            },
                        ]
                    },
                    headers=auth_headers,
                ).status_code
                == 201
            )
            search_resp = client.post(
                f"/collections/{sentinel_collection}/search",
                json={
                    "query": [0.98765, 0.12345, 0.0],
                    "k": 2,
                    "metric": "cosine",
                },
                headers=auth_headers,
            )
            assert search_resp.status_code == 200
            assert search_resp.json()["results"][0]["vector_id"] == sentinel_vec

            # Missing collection & dimension mismatch searches count bounded failures
            assert (
                client.post(
                    "/collections/does_not_exist/search",
                    json={"query": [1.0, 0.0, 0.0]},
                    headers=auth_headers,
                ).status_code
                == 404
            )
            assert (
                client.post(
                    f"/collections/{sentinel_collection}/search",
                    json={"query": [1.0, 0.0]},
                    headers=auth_headers,
                ).status_code
                == 422
            )

            # /metrics scrape must execute ZERO PostgreSQL queries
            sql_during_scrape: list[str] = []

            def _capture_sql(
                _conn, _cursor, statement, _parameters, _context, _executemany
            ):
                sql_during_scrape.append(statement)

            event.listen(pg_res_engine, "before_cursor_execute", _capture_sql)
            try:
                scrape = client.get("/metrics")
            finally:
                event.remove(
                    pg_res_engine, "before_cursor_execute", _capture_sql
                )

            assert scrape.status_code == 200
            assert sql_during_scrape == []
    finally:
        application.dependency_overrides.clear()
        _cleanup_redis_prefix(prefix)

    # Monitor task must be stopped after TestClient exits
    assert getattr(application.state, "resource_monitor", None) is None

    metrics_text = scrape.text
    families = {
        fam.name: fam for fam in text_string_to_metric_families(metrics_text)
    }
    expected_families = {
        "vectorforge_http_requests",
        "vectorforge_http_request_duration_seconds",
        "vectorforge_http_requests_in_progress",
        "vectorforge_postgres_pool_size",
        "vectorforge_postgres_pool_checked_out",
        "vectorforge_postgres_pool_checked_in",
        "vectorforge_postgres_pool_overflow",
        "vectorforge_postgres_connection_checkouts",
        "vectorforge_postgres_connection_checkout_errors",
        "vectorforge_postgres_query_duration_seconds",
        "vectorforge_postgres_query_failures",
        "vectorforge_redis_up",
        "vectorforge_redis_memory_used_bytes",
        "vectorforge_redis_connected_clients",
        "vectorforge_redis_commands_processed_total",
        "vectorforge_redis_command_duration_seconds",
        "vectorforge_redis_command_errors",
        "vectorforge_search_duration_seconds",
        "vectorforge_search_vectors_scanned",
        "vectorforge_search_failures",
        "vectorforge_process_resident_memory_bytes",
        "vectorforge_process_cpu_percent",
    }
    assert expected_families.issubset(families.keys())

    # Exact metric value checks
    assert (
        metrics.registry.get_sample_value("vectorforge_redis_up") == 1.0
    )
    assert (
        metrics.registry.get_sample_value("vectorforge_redis_memory_used_bytes")
        or 0.0
    ) > 0.0
    assert (
        metrics.registry.get_sample_value("vectorforge_redis_connected_clients")
        or 0.0
    ) >= 1.0
    assert (
        metrics.registry.get_sample_value(
            "vectorforge_redis_commands_processed_total"
        )
        or 0.0
    ) > 0.0
    assert (
        metrics.registry.get_sample_value(
            "vectorforge_postgres_pool_size"
        )
        == 8.0
    )
    assert (
        metrics.registry.get_sample_value(
            "vectorforge_postgres_connection_checkouts_total"
        )
        or 0.0
    ) >= 1.0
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
        == 1.0
    )
    assert (
        metrics.registry.get_sample_value(
            "vectorforge_process_resident_memory_bytes"
        )
        or 0.0
    ) > 0.0

    # Privacy checks: zero customer/credential/vector leakage in Prometheus output
    for forbidden in (
        str(tenant.id),
        sentinel_tenant,
        issued.full_key,
        issued.public_id,
        issued.secret,
        issued.key_hash,
        sentinel_collection,
        sentinel_vec,
        sentinel_meta_k,
        sentinel_meta_v,
        "0.98765",
        "0.12345",
        "vectorforge_test",
        "127.0.0.1:5435",
        "127.0.0.1:6380",
    ):
        assert forbidden not in metrics_text


def test_redis_monitoring_outage_updates_gauge_and_rate_limiter_fails_closed(
    pg_res_engine: Engine,
    pg_res_session_factory: sessionmaker[Session],
):
    application, metrics, prefix = _wire_monitored_app(
        pg_res_engine,
        pg_res_session_factory,
        redis_url="redis://127.0.0.1:59993/1",
        monitor_interval_seconds=0.1,
    )
    _, issued = bootstrap_tenant(
        "res-outage-ws", "k1", session_factory=pg_res_session_factory
    )
    auth_headers = {"Authorization": f"Bearer {issued.full_key}"}

    try:
        with TestClient(application) as client:
            resp_503 = client.get("/collections", headers=auth_headers)
            assert resp_503.status_code == 503
            assert metrics.registry.get_sample_value("vectorforge_redis_up") == 0.0

            # Recover live Redis client -> both monitor and protected APIs recover
            live_client = create_test_redis_client()
            application.state.redis = live_client
            application.dependency_overrides[get_redis_client] = lambda: (
                live_client
            )
            try:
                assert (
                    client.get("/collections", headers=auth_headers).status_code
                    == 200
                )
                assert client.portal is not None
                client.portal.call(
                    application.state.resource_monitor.collect_once
                )
                assert (
                    metrics.registry.get_sample_value("vectorforge_redis_up")
                    == 1.0
                )
            finally:
                assert client.portal is not None
                client.portal.call(live_client.aclose)
    finally:
        application.dependency_overrides.clear()
        _cleanup_redis_prefix(prefix)


def test_concurrent_searches_update_scan_counts_and_monitor_cancels_cleanly(
    pg_res_engine: Engine,
    pg_res_session_factory: sessionmaker[Session],
):
    application, metrics, prefix = _wire_monitored_app(
        pg_res_engine,
        pg_res_session_factory,
        monitor_interval_seconds=0.05,
    )
    _, issued = bootstrap_tenant(
        "res-conc-ws", "conc-key", session_factory=pg_res_session_factory
    )
    auth_headers = {"Authorization": f"Bearer {issued.full_key}"}

    with TestClient(application) as client:
        assert (
            client.post(
                "/collections",
                json={"name": "conc_col", "dimension": 2},
                headers=auth_headers,
            ).status_code
            == 201
        )
        assert (
            client.post(
                "/collections/conc_col/vectors/batch",
                json={
                    "vectors": [
                        {"vector_id": "v1", "values": [1.0, 0.0]},
                        {"vector_id": "v2", "values": [0.0, 1.0]},
                        {"vector_id": "v3", "values": [1.0, 1.0]},
                    ]
                },
                headers=auth_headers,
            ).status_code
            == 201
        )

    async def _run_concurrent_searches() -> list[httpx.Response]:
        async with application.router.lifespan_context(application):
            transport = httpx.ASGITransport(app=application)
            async with httpx.AsyncClient(
                transport=transport, base_url="http://testserver"
            ) as async_client:
                tasks = [
                    async_client.post(
                        "/collections/conc_col/search",
                        json={"query": [1.0, 0.0], "k": 2, "metric": "euclidean"},
                        headers=auth_headers,
                    )
                    for _ in range(6)
                ]
                return await asyncio.gather(*tasks)

    try:
        responses = asyncio.run(_run_concurrent_searches())
    finally:
        application.dependency_overrides.clear()
        _cleanup_redis_prefix(prefix)

    assert all(r.status_code == 200 for r in responses)
    assert getattr(application.state, "resource_monitor", None) is None
    assert (
        metrics.registry.get_sample_value(
            "vectorforge_search_vectors_scanned_total",
            {"metric": "euclidean"},
        )
        == 18.0
    )
    assert (
        metrics.registry.get_sample_value(
            "vectorforge_search_duration_seconds_count",
            {"metric": "euclidean", "outcome": "success"},
        )
        == 6.0
    )
