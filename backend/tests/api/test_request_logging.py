import asyncio
import io
import json
import logging
import re
import uuid
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from alembic.config import Config
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text
from sqlalchemy.orm import Session, sessionmaker

from alembic import command
from app.api.dependencies import (
    get_auth_session_factory,
    get_db,
    get_vector_search_service,
)
from app.core.exceptions import StorageError
from app.core.logging import (
    REQUEST_ID_HEADER,
    VECTORFORGE_LOGGER_NAME,
    JsonLogFormatter,
    configure_logging,
    get_logger,
    get_request_id,
)
from app.database.session import (
    create_db_engine,
    create_session_factory,
)
from app.services.search_service import VectorSearchService
from scripts.bootstrap_tenant import bootstrap_tenant
from tests.isolation import get_validated_test_database_url

_BACKEND_DIR = Path(__file__).resolve().parents[2]
_ISO_UTC_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$")


@pytest.fixture(scope="module")
def pg_log_engine() -> Iterator[Engine]:
    """Create a migrated PostgreSQL engine for request logging tests."""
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
def pg_log_session_factory(pg_log_engine: Engine) -> sessionmaker[Session]:
    """Session factory bound to the PostgreSQL test database."""
    return create_session_factory(pg_log_engine)


@pytest.fixture(autouse=True)
def clean_log_tables(pg_log_engine: Engine) -> None:
    """Truncate PostgreSQL tables between request logging tests."""
    with pg_log_engine.begin() as connection:
        connection.execute(
            text("TRUNCATE TABLE vectors, collections, api_keys, tenants CASCADE")
        )


@pytest.fixture
def captured_json_logs() -> Iterator[io.StringIO]:
    """Capture structured JSON lines emitted through the VectorForge logger."""
    logger = configure_logging()
    buf = io.StringIO()
    json_handlers = [
        h
        for h in logger.handlers
        if getattr(h, "_vectorforge_json_handler", False)
    ]
    assert len(json_handlers) == 1
    handler = json_handlers[0]
    assert isinstance(handler, logging.StreamHandler)
    previous_stream = handler.setStream(buf)
    try:
        yield buf
    finally:
        handler.setStream(previous_stream)


def _parse_json_lines(buf: io.StringIO) -> list[dict[str, object]]:
    lines = [line for line in buf.getvalue().splitlines() if line.strip()]
    return [json.loads(line) for line in lines]


def _wire_pg_app(
    pg_log_session_factory: sessionmaker[Session],
    isolated_app_factory,
) -> FastAPI:
    application = isolated_app_factory()

    def _override_get_db() -> Iterator[Session]:
        session = pg_log_session_factory()
        try:
            yield session
        finally:
            session.close()

    application.dependency_overrides[get_db] = _override_get_db
    application.dependency_overrides[get_auth_session_factory] = lambda: (
        pg_log_session_factory
    )
    application.dependency_overrides[get_vector_search_service] = lambda: (
        VectorSearchService(pg_log_session_factory)
    )
    return application


def test_request_id_generation_validation_reset_and_error_propagation(
    pg_log_session_factory: sessionmaker[Session],
    captured_json_logs: io.StringIO,
    isolated_app_factory,
):
    application = _wire_pg_app(pg_log_session_factory, isolated_app_factory)

    observed_inside: list[str | None] = []

    @application.get("/_ctx_probe")
    def _ctx_probe() -> dict[str, str | None]:
        observed_inside.append(get_request_id())
        return {"request_id": get_request_id()}

    @application.get("/_boom_probe")
    def _boom_probe() -> None:
        observed_inside.append(get_request_id())
        raise RuntimeError(
            "postgresql+psycopg://admin:SENTINEL_DB_PASS_555@db:5435/prod"
        )

    @application.get("/_storage_probe")
    def _storage_probe() -> None:
        raise StorageError("low-level failure")

    try:
        assert get_request_id() is None
        with TestClient(application, raise_server_exceptions=False) as client:
            # 1. Absent X-Request-ID generates a canonical UUID
            resp_generated = client.get("/_ctx_probe")
            assert resp_generated.status_code == 200
            gen_id = resp_generated.headers.get(REQUEST_ID_HEADER)
            assert gen_id is not None
            assert str(uuid.UUID(gen_id)) == gen_id
            assert resp_generated.json()["request_id"] == gen_id
            assert get_request_id() is None

            # 2. Valid UUID is preserved and normalized canonically
            supplied_uuid = str(uuid.uuid4()).upper()
            resp_preserved = client.get(
                "/health", headers={REQUEST_ID_HEADER: supplied_uuid}
            )
            assert resp_preserved.status_code == 200
            assert resp_preserved.headers[REQUEST_ID_HEADER] == supplied_uuid.lower()
            assert get_request_id() is None

            # 3. Invalid, braced, URN, and oversized IDs are rejected & replaced
            for bad_id in (
                "not-a-uuid",
                f"{{{uuid.uuid4()}}}",
                f"urn:uuid:{uuid.uuid4()}",
                uuid.uuid4().hex,
                "x" * 2048,
                "   ",
            ):
                resp_bad = client.get(
                    "/health", headers={REQUEST_ID_HEADER: bad_id}
                )
                effective = resp_bad.headers[REQUEST_ID_HEADER]
                assert effective != bad_id
                assert str(uuid.UUID(effective)) == effective

            # 4. Handled 401 and 500 error responses receive request IDs
            unauth_id = str(uuid.uuid4())
            unauth_resp = client.get(
                "/collections", headers={REQUEST_ID_HEADER: unauth_id}
            )
            assert unauth_resp.status_code == 401
            assert unauth_resp.headers[REQUEST_ID_HEADER] == unauth_id

            storage_id = str(uuid.uuid4())
            storage_resp = client.get(
                "/_storage_probe", headers={REQUEST_ID_HEADER: storage_id}
            )
            assert storage_resp.status_code == 500
            assert storage_resp.headers[REQUEST_ID_HEADER] == storage_id

            # 5. Unhandled exceptions propagate request ID and reset ContextVar
            boom_id = str(uuid.uuid4())
            boom_resp = client.get(
                "/_boom_probe", headers={REQUEST_ID_HEADER: boom_id}
            )
            assert boom_resp.status_code == 500
            assert boom_resp.headers[REQUEST_ID_HEADER] == boom_id
            assert "SENTINEL_DB_PASS_555" not in boom_resp.text
            assert get_request_id() is None

            # ContextVar does not leak into subsequent request
            next_resp = client.get("/_ctx_probe")
            assert next_resp.headers[REQUEST_ID_HEADER] != boom_id
    finally:
        application.dependency_overrides.clear()

    records = _parse_json_lines(captured_json_logs)
    boom_logs = [r for r in records if r.get("request_id") == boom_id]
    assert len(boom_logs) == 1
    assert boom_logs[0]["event"] == "http.request.failed"
    assert boom_logs[0]["level"] == "ERROR"
    assert boom_logs[0]["route"] == "/_boom_probe"
    assert boom_logs[0]["method"] == "GET"
    assert boom_logs[0]["exception_type"] == "RuntimeError"
    assert "SENTINEL_DB_PASS_555" not in json.dumps(boom_logs[0])


def test_structured_logs_use_route_templates_and_prevent_duplicate_handlers(
    pg_log_session_factory: sessionmaker[Session],
    captured_json_logs: io.StringIO,
    isolated_app_factory,
):
    root_before = len(logging.getLogger().handlers)
    for _ in range(5):
        isolated_app_factory()
    vf_logger = logging.getLogger(VECTORFORGE_LOGGER_NAME)
    json_handlers = [
        h
        for h in vf_logger.handlers
        if getattr(h, "_vectorforge_json_handler", False)
    ]
    assert len(json_handlers) == 1
    assert len(logging.getLogger().handlers) == root_before

    # Ensure exception formatting never dumps raw secret strings.
    formatter = JsonLogFormatter()
    try:
        raise ValueError("secret-db-url=postgresql+psycopg://pw@host/db")
    except ValueError as exc:
        record = logging.LogRecord(
            name="vectorforge.test",
            level=logging.ERROR,
            pathname=__file__,
            lineno=1,
            msg="sanitized",
            args=(),
            exc_info=(type(exc), exc, exc.__traceback__),
        )
    formatted = json.loads(formatter.format(record))
    assert formatted["exception_type"] == "ValueError"
    assert "secret-db-url" not in json.dumps(formatted)

    # Exercise end-to-end PostgreSQL requests with sensitive sentinel values.
    _, issued = bootstrap_tenant(
        f"log-tenant-{uuid.uuid4().hex[:8]}",
        "log-key",
        session_factory=pg_log_session_factory,
    )
    sentinel_collection = "SENTINEL_SECRET_COLLECTION_991"
    sentinel_vector_id = "SENTINEL_VECTOR_ID_882"
    sentinel_meta_key = "SECRET_META_KEY"
    sentinel_meta_val = "TOP_SECRET_META_VALUE_773"
    sentinel_qp = "SENSITIVE_QUERY_PARAM_664"
    auth_headers = {"Authorization": f"Bearer {issued.full_key}"}

    application = _wire_pg_app(pg_log_session_factory, isolated_app_factory)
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
                    f"/collections/{sentinel_collection}/vectors",
                    json={
                        "vector_id": sentinel_vector_id,
                        "values": [0.12345, 0.67891, -0.24681],
                        "metadata": {sentinel_meta_key: sentinel_meta_val},
                    },
                    headers=auth_headers,
                ).status_code
                == 201
            )
            search_resp = client.post(
                f"/collections/{sentinel_collection}/search?q={sentinel_qp}",
                json={
                    "query": [0.12345, 0.67891, -0.24681],
                    "k": 3,
                    "metric": "cosine",
                },
                headers=auth_headers,
            )
            assert search_resp.status_code == 200
            search_req_id = search_resp.headers[REQUEST_ID_HEADER]

            # Unmatched route logs '<unmatched>', not raw URL text
            missing_route_resp = client.get("/no/such/SENSITIVE_PATH_123")
            assert missing_route_resp.status_code == 404
    finally:
        application.dependency_overrides.clear()

    raw_log_text = captured_json_logs.getvalue()
    records = _parse_json_lines(captured_json_logs)
    assert len(records) == 4

    for entry in records:
        assert _ISO_UTC_RE.fullmatch(str(entry["timestamp"])) is not None
        assert entry["level"] == "INFO"
        assert entry["logger"] == "vectorforge.http"
        assert entry["event"] == "http.request.completed"
        assert isinstance(entry["request_id"], str)
        assert entry["duration_ms"] >= 0.0

    routes = [entry["route"] for entry in records]
    assert routes == [
        "/collections",
        "/collections/{collection_name}/vectors",
        "/collections/{collection_name}/search",
        "<unmatched>",
    ]
    search_log = records[2]
    assert search_log["request_id"] == search_req_id
    assert search_log["method"] == "POST"
    assert search_log["status_code"] == 200

    for sensitive_sentinel in (
        issued.full_key,
        issued.secret,
        issued.public_id,
        issued.key_hash,
        "Bearer",
        sentinel_collection,
        sentinel_vector_id,
        sentinel_meta_key,
        sentinel_meta_val,
        sentinel_qp,
        "SENSITIVE_PATH_123",
        "0.12345",
        "0.67891",
        "vectorforge_test",
    ):
        assert sensitive_sentinel not in raw_log_text


def test_concurrent_async_requests_isolate_request_ids_and_contextvar(
    pg_log_session_factory: sessionmaker[Session],
    captured_json_logs: io.StringIO,
    isolated_app_factory,
):
    application = _wire_pg_app(pg_log_session_factory, isolated_app_factory)
    child_logger = get_logger("audit.async")
    observed_pairs: list[tuple[str, str | None]] = []

    @application.get("/_async_trace/{slot}")
    async def _async_trace(slot: int) -> dict[str, object]:
        first_seen = get_request_id()
        await asyncio.sleep(0.015 if slot % 2 == 0 else 0.005)
        second_seen = get_request_id()
        child_logger.info("async.step", extra={"slot": slot})
        observed_pairs.append((str(first_seen), second_seen))
        return {"slot": slot, "request_id": second_seen}

    async def _run_concurrent() -> list[tuple[str | None, httpx.Response]]:
        transport = httpx.ASGITransport(app=application)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://testserver"
        ) as async_client:
            tasks = []
            expected_ids: list[str | None] = []
            for idx in range(12):
                req_id = str(uuid.uuid4()) if idx % 2 == 0 else None
                expected_ids.append(req_id)
                hdrs = {REQUEST_ID_HEADER: req_id} if req_id else {}
                tasks.append(
                    async_client.get(f"/_async_trace/{idx}", headers=hdrs)
                )
            responses = await asyncio.gather(*tasks)
            return list(zip(expected_ids, responses, strict=True))

    try:
        results = asyncio.run(_run_concurrent())
    finally:
        application.dependency_overrides.clear()

    assert get_request_id() is None
    assert len(observed_pairs) == 12
    for first_seen, second_seen in observed_pairs:
        assert first_seen == second_seen

    seen_ids: set[str] = set()
    for expected_id, resp in results:
        assert resp.status_code == 200
        actual_id = resp.headers[REQUEST_ID_HEADER]
        assert resp.json()["request_id"] == actual_id
        if expected_id is not None:
            assert actual_id == expected_id
        seen_ids.add(actual_id)

    assert len(seen_ids) == 12

    records = _parse_json_lines(captured_json_logs)
    http_records = [r for r in records if r["event"] == "http.request.completed"]
    step_records = [r for r in records if r["event"] == "async.step"]
    assert len(http_records) == 12
    assert len(step_records) == 12
    assert {r["request_id"] for r in step_records} == seen_ids
    assert {r["request_id"] for r in http_records} == seen_ids
