import asyncio
import contextlib
import io
import json
import logging
import uuid
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from alembic.config import Config
from fastapi import FastAPI
from fastapi.testclient import TestClient
from prometheus_client import CONTENT_TYPE_LATEST, CollectorRegistry
from prometheus_client.parser import text_string_to_metric_families
from sqlalchemy import Engine, text
from sqlalchemy.orm import Session, sessionmaker

import app.database.session as session_module
from alembic import command
from app.api.dependencies import (
    get_auth_session_factory,
    get_db,
    get_vector_search_service,
)
from app.core.exceptions import StorageError
from app.core.logging import REQUEST_ID_HEADER, configure_logging
from app.core.metrics import (
    HTTP_REQUEST_DURATION_BUCKETS,
    HttpMetrics,
    create_metrics,
)
from app.core.metrics_middleware import RequestMetricsMiddleware
from app.database.session import (
    create_db_engine,
    create_session_factory,
)
from app.services.search_service import VectorSearchService
from scripts.bootstrap_tenant import bootstrap_tenant
from tests.isolation import get_validated_test_database_url

_BACKEND_DIR = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def pg_metrics_engine() -> Iterator[Engine]:
    """Create a migrated PostgreSQL engine for metrics API tests."""
    test_db_url = get_validated_test_database_url("TEST_DATABASE_URL")
    alembic_cfg = Config(str(_BACKEND_DIR / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(_BACKEND_DIR / "alembic"))
    alembic_cfg.set_main_option("sqlalchemy.url", test_db_url)
    command.upgrade(alembic_cfg, "head")

    engine = create_db_engine(test_db_url)
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture(scope="module")
def pg_metrics_session_factory(
    pg_metrics_engine: Engine,
) -> sessionmaker[Session]:
    """Session factory bound to the PostgreSQL test database."""
    return create_session_factory(pg_metrics_engine)


@pytest.fixture(autouse=True)
def clean_metrics_tables(pg_metrics_engine: Engine) -> None:
    """Truncate PostgreSQL tables between metrics API tests."""
    with pg_metrics_engine.begin() as connection:
        connection.execute(
            text("TRUNCATE TABLE vectors, collections, api_keys, tenants CASCADE")
        )


def _wire_app(
    isolated_app_factory,
    pg_metrics_session_factory: sessionmaker[Session] | None = None,
) -> tuple[FastAPI, HttpMetrics]:
    isolated_metrics = create_metrics(CollectorRegistry())
    application = isolated_app_factory(metrics=isolated_metrics)
    if pg_metrics_session_factory is not None:

        def _override_get_db() -> Iterator[Session]:
            session = pg_metrics_session_factory()
            try:
                yield session
            finally:
                session.close()

        application.dependency_overrides[get_db] = _override_get_db
        application.dependency_overrides[get_auth_session_factory] = lambda: (
            pg_metrics_session_factory
        )
        application.dependency_overrides[get_vector_search_service] = lambda: (
            VectorSearchService(pg_metrics_session_factory)
        )
    return application, isolated_metrics


def _sample(
    metrics: HttpMetrics,
    metric_name: str,
    sample_name: str,
    labels: dict[str, str],
) -> float | None:
    return metrics.registry.get_sample_value(
        sample_name,
        labels=labels,
    )


def test_counters_and_histograms_track_statuses_and_exclude_metrics_endpoint(
    pg_metrics_session_factory: sessionmaker[Session],
    isolated_app_factory,
):
    application, metrics = _wire_app(
        isolated_app_factory, pg_metrics_session_factory
    )

    @application.get("/_boom_500")
    def _boom_500() -> None:
        raise RuntimeError("secret_internal_error")

    @application.get("/_storage_500")
    def _storage_500() -> None:
        raise StorageError("db failure")

    _, issued = bootstrap_tenant(
        f"metrics-ws-{uuid.uuid4().hex[:8]}",
        "metrics-key",
        session_factory=pg_metrics_session_factory,
    )
    auth_headers = {"Authorization": f"Bearer {issued.full_key}"}

    try:
        with TestClient(application, raise_server_exceptions=False) as client:
            # 200 GET /health
            assert client.get("/health").status_code == 200
            # 401 GET /collections without token
            assert client.get("/collections").status_code == 401
            # 404 GET /collections/{collection_name} missing
            assert (
                client.get(
                    "/collections/missing-col", headers=auth_headers
                ).status_code
                == 404
            )
            # 422 POST /collections invalid payload
            assert (
                client.post(
                    "/collections",
                    json={"name": "", "dimension": 0},
                    headers=auth_headers,
                ).status_code
                == 422
            )
            # 500 StorageError and 500 unhandled RuntimeError
            assert client.get("/_storage_500").status_code == 500
            assert client.get("/_boom_500").status_code == 500

            # Multiple scrapes of /metrics must never record self-metrics
            for _ in range(3):
                scrape = client.get("/metrics")
                assert scrape.status_code == 200
                assert scrape.headers["content-type"] == CONTENT_TYPE_LATEST
    finally:
        application.dependency_overrides.clear()

    # Exact status counters
    assert (
        _sample(
            metrics,
            "vectorforge_http_requests",
            "vectorforge_http_requests_total",
            {"method": "GET", "route": "/health", "status_code": "200"},
        )
        == 1.0
    )
    assert (
        _sample(
            metrics,
            "vectorforge_http_requests",
            "vectorforge_http_requests_total",
            {"method": "GET", "route": "/collections", "status_code": "401"},
        )
        == 1.0
    )
    assert (
        _sample(
            metrics,
            "vectorforge_http_requests",
            "vectorforge_http_requests_total",
            {
                "method": "GET",
                "route": "/collections/{collection_name}",
                "status_code": "404",
            },
        )
        == 1.0
    )
    assert (
        _sample(
            metrics,
            "vectorforge_http_requests",
            "vectorforge_http_requests_total",
            {"method": "POST", "route": "/collections", "status_code": "422"},
        )
        == 1.0
    )
    assert (
        _sample(
            metrics,
            "vectorforge_http_requests",
            "vectorforge_http_requests_total",
            {"method": "GET", "route": "/_storage_500", "status_code": "500"},
        )
        == 1.0
    )
    assert (
        _sample(
            metrics,
            "vectorforge_http_requests",
            "vectorforge_http_requests_total",
            {"method": "GET", "route": "/_boom_500", "status_code": "500"},
        )
        == 1.0
    )

    # /metrics excluded from counters and histograms
    assert (
        _sample(
            metrics,
            "vectorforge_http_requests",
            "vectorforge_http_requests_total",
            {"method": "GET", "route": "/metrics", "status_code": "200"},
        )
        is None
    )

    # Duration histogram counts & non-negative sums
    for method, route in (
        ("GET", "/health"),
        ("GET", "/collections"),
        ("GET", "/collections/{collection_name}"),
        ("POST", "/collections"),
        ("GET", "/_storage_500"),
        ("GET", "/_boom_500"),
    ):
        cnt = _sample(
            metrics,
            "vectorforge_http_request_duration_seconds",
            "vectorforge_http_request_duration_seconds_count",
            {"method": method, "route": route},
        )
        total_sec = _sample(
            metrics,
            "vectorforge_http_request_duration_seconds",
            "vectorforge_http_request_duration_seconds_sum",
            {"method": method, "route": route},
        )
        assert cnt == 1.0
        assert total_sec is not None and total_sec >= 0.0

    # Parse exposition text strictly using Prometheus parser
    families = {
        fam.name: fam
        for fam in text_string_to_metric_families(scrape.text)
    }
    assert {
        "vectorforge_http_requests",
        "vectorforge_http_request_duration_seconds",
        "vectorforge_http_requests_in_progress",
    }.issubset(families.keys())
    bucket_les = {
        sample.labels["le"]
        for sample in families[
            "vectorforge_http_request_duration_seconds"
        ].samples
        if sample.name.endswith("_bucket")
    }
    for threshold in HTTP_REQUEST_DURATION_BUCKETS:
        assert str(threshold) in bucket_les
    assert "+Inf" in bucket_les


def test_in_progress_gauge_handles_concurrency_errors_and_cancellation(
    isolated_app_factory,
):
    application, metrics = _wire_app(isolated_app_factory)
    entered = asyncio.Event()
    release = asyncio.Event()

    @application.get("/_hold")
    async def _hold() -> dict[str, str]:
        entered.set()
        await release.wait()
        return {"ok": "true"}

    @application.get("/_fail")
    async def _fail() -> None:
        raise RuntimeError("boom")

    async def _exercise() -> None:
        transport = httpx.ASGITransport(app=application)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://testserver"
        ) as async_client:
            task_hold = asyncio.create_task(async_client.get("/_hold"))
            await entered.wait()

            # Gauge must reflect active in-flight request
            assert (
                _sample(
                    metrics,
                    "vectorforge_http_requests_in_progress",
                    "vectorforge_http_requests_in_progress",
                    {"method": "GET", "route": "/_hold"},
                )
                == 1.0
            )
            release.set()
            resp = await task_hold
            assert resp.status_code == 200
            assert (
                _sample(
                    metrics,
                    "vectorforge_http_requests_in_progress",
                    "vectorforge_http_requests_in_progress",
                    {"method": "GET", "route": "/_hold"},
                )
                == 0.0
            )

            # Exception leaves gauge back at 0.0
            with contextlib.suppress(RuntimeError):
                await async_client.get("/_fail")
            assert (
                _sample(
                    metrics,
                    "vectorforge_http_requests_in_progress",
                    "vectorforge_http_requests_in_progress",
                    {"method": "GET", "route": "/_fail"},
                )
                == 0.0
            )

            # Cancelled request must also decrement the gauge cleanly
            entered.clear()
            release.clear()
            cancelled_task = asyncio.create_task(async_client.get("/_hold"))
            await entered.wait()
            assert (
                _sample(
                    metrics,
                    "vectorforge_http_requests_in_progress",
                    "vectorforge_http_requests_in_progress",
                    {"method": "GET", "route": "/_hold"},
                )
                == 1.0
            )
            cancelled_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await cancelled_task
            assert (
                _sample(
                    metrics,
                    "vectorforge_http_requests_in_progress",
                    "vectorforge_http_requests_in_progress",
                    {"method": "GET", "route": "/_hold"},
                )
                == 0.0
            )

    asyncio.run(_exercise())


def test_cardinality_and_privacy_never_expose_identifiers_or_secrets(
    pg_metrics_session_factory: sessionmaker[Session],
    isolated_app_factory,
):
    application, metrics = _wire_app(
        isolated_app_factory, pg_metrics_session_factory
    )
    tenant, issued = bootstrap_tenant(
        "SENSITIVE_TENANT_NAME_111",
        "metrics-priv-key",
        session_factory=pg_metrics_session_factory,
    )
    auth_headers = {"Authorization": f"Bearer {issued.full_key}"}

    col_1 = "PRIVATE_COL_ONE_222"
    col_2 = "PRIVATE_COL_TWO_333"
    vec_1 = "PRIVATE_VEC_A_444"
    vec_2 = "PRIVATE_VEC_B_555"
    req_id_1 = str(uuid.uuid4())
    req_id_2 = str(uuid.uuid4())

    try:
        with TestClient(application) as client:
            for col_name, vec_id, rid in (
                (col_1, vec_1, req_id_1),
                (col_2, vec_2, req_id_2),
            ):
                assert (
                    client.post(
                        "/collections?secret_qp=LEAK_QUERY_666",
                        json={"name": col_name, "dimension": 2},
                        headers={**auth_headers, REQUEST_ID_HEADER: rid},
                    ).status_code
                    == 201
                )
                assert (
                    client.post(
                        f"/collections/{col_name}/vectors",
                        json={
                            "vector_id": vec_id,
                            "values": [0.123456, 0.654321],
                            "metadata": {"SECRET_META_KEY": "SECRET_META_VAL_777"},
                        },
                        headers=auth_headers,
                    ).status_code
                    == 201
                )
                assert (
                    client.get(
                        f"/collections/{col_name}/vectors/{vec_id}",
                        headers=auth_headers,
                    ).status_code
                    == 200
                )
                assert (
                    client.post(
                        f"/collections/{col_name}/search",
                        json={"query": [0.123456, 0.654321], "k": 2},
                        headers=auth_headers,
                    ).status_code
                    == 200
                )

            # Arbitrary unmatched paths fold into one bounded '<unmatched>' label
            assert client.get("/unmatched/attacker-id-1").status_code == 404
            assert client.get("/unmatched/attacker-id-2").status_code == 404

            metrics_text = client.get("/metrics").text
    finally:
        application.dependency_overrides.clear()

    # Different collection & vector paths aggregate into identical template series
    assert (
        _sample(
            metrics,
            "vectorforge_http_requests",
            "vectorforge_http_requests_total",
            {
                "method": "GET",
                "route": "/collections/{collection_name}/vectors/{vector_id}",
                "status_code": "200",
            },
        )
        == 2.0
    )
    assert (
        _sample(
            metrics,
            "vectorforge_http_requests",
            "vectorforge_http_requests_total",
            {
                "method": "POST",
                "route": "/collections/{collection_name}/search",
                "status_code": "200",
            },
        )
        == 2.0
    )
    assert (
        _sample(
            metrics,
            "vectorforge_http_requests",
            "vectorforge_http_requests_total",
            {"method": "GET", "route": "<unmatched>", "status_code": "404"},
        )
        == 2.0
    )

    for forbidden in (
        str(tenant.id),
        "SENSITIVE_TENANT_NAME_111",
        issued.full_key,
        issued.public_id,
        issued.secret,
        issued.key_hash,
        col_1,
        col_2,
        vec_1,
        vec_2,
        req_id_1,
        req_id_2,
        "LEAK_QUERY_666",
        "SECRET_META_KEY",
        "SECRET_META_VAL_777",
        "0.123456",
        "0.654321",
        "attacker-id-1",
        "attacker-id-2",
    ):
        assert forbidden not in metrics_text


def test_concurrent_requests_and_lifecycle_preserve_logs_and_isolation(
    isolated_app_factory,
    monkeypatch,
):
    # Repeated app creations reuse default registry cleanly with no errors
    default_apps = [isolated_app_factory() for _ in range(4)]
    assert len(default_apps) == 4

    # Scraping /metrics must not require PostgreSQL or call session factories
    def fail_db(*_args, **_kwargs):
        raise AssertionError("Metrics endpoint must never touch database")

    monkeypatch.setattr(session_module, "get_default_engine", fail_db)
    monkeypatch.setattr(session_module, "get_default_session_factory", fail_db)

    isolated_app, metrics = _wire_app(isolated_app_factory)
    logger = configure_logging()
    buf = io.StringIO()
    handler = next(
        h
        for h in logger.handlers
        if getattr(h, "_vectorforge_json_handler", False)
    )
    assert isinstance(handler, logging.StreamHandler)
    previous_stream = handler.setStream(buf)

    @isolated_app.get("/_work/{slot}")
    async def _work(slot: int) -> dict[str, int]:
        await asyncio.sleep(0.005)
        return {"slot": slot}

    async def _run() -> list[httpx.Response]:
        transport = httpx.ASGITransport(app=isolated_app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://testserver"
        ) as async_client:
            tasks = [async_client.get(f"/_work/{i}") for i in range(15)]
            return await asyncio.gather(*tasks)

    try:
        responses = asyncio.run(_run())
        with TestClient(isolated_app) as client:
            scrape = client.get("/metrics")
            assert scrape.status_code == 200
    finally:
        handler.setStream(previous_stream)

    assert all(r.status_code == 200 for r in responses)
    request_ids = {r.headers[REQUEST_ID_HEADER] for r in responses}
    assert len(request_ids) == 15

    assert (
        _sample(
            metrics,
            "vectorforge_http_requests",
            "vectorforge_http_requests_total",
            {"method": "GET", "route": "/_work/{slot}", "status_code": "200"},
        )
        == 15.0
    )
    assert (
        _sample(
            metrics,
            "vectorforge_http_request_duration_seconds",
            "vectorforge_http_request_duration_seconds_count",
            {"method": "GET", "route": "/_work/{slot}"},
        )
        == 15.0
    )
    assert (
        _sample(
            metrics,
            "vectorforge_http_requests_in_progress",
            "vectorforge_http_requests_in_progress",
            {"method": "GET", "route": "/_work/{slot}"},
        )
        == 0.0
    )

    # JSON structured logging remains valid for all requests
    log_lines = [
        json.loads(line)
        for line in buf.getvalue().splitlines()
        if line.strip()
    ]
    assert len(log_lines) == 16  # 15 /_work + 1 /metrics scrape
    assert {entry["route"] for entry in log_lines} == {
        "/_work/{slot}",
        "/metrics",
    }

    # Verify non-HTTP ASGI scope passthrough
    async def _verify_non_http() -> None:
        called = False

        async def dummy_app(_scope, _receive, _send) -> None:
            nonlocal called
            called = True

        mw = RequestMetricsMiddleware(dummy_app, metrics=metrics)
        await mw({"type": "lifespan"}, None, None)  # type: ignore[arg-type]
        assert called is True

    asyncio.run(_verify_non_http())
