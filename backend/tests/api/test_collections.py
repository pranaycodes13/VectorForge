import uuid
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path

import pytest
from alembic.config import Config
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine, event, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

import app.database.session as session_module
from alembic import command
from app.api.dependencies import (
    get_auth_session_factory,
    get_db,
    get_readiness_session_factory,
)
from app.core.vector import Vector
from app.database.models import TenantRecord
from app.database.session import (
    create_db_engine,
    create_session_factory,
)
from app.security.api_keys import IssuedApiKey
from app.services.collection_service import CollectionService
from app.storage.repository import VectorRepository
from scripts.bootstrap_tenant import bootstrap_tenant
from tests.isolation import get_validated_test_database_url

_BACKEND_DIR = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def pg_api_engine() -> Iterator[Engine]:
    """Create a migrated PostgreSQL engine for collection API tests."""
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
def pg_api_session_factory(pg_api_engine: Engine) -> sessionmaker[Session]:
    """Provide a session factory bound to the PostgreSQL test database."""
    return create_session_factory(pg_api_engine)


@pytest.fixture(autouse=True)
def clean_api_tables(pg_api_engine: Engine) -> None:
    """Reset PostgreSQL tables between collection API tests."""
    with pg_api_engine.begin() as connection:
        connection.execute(
            text("TRUNCATE TABLE vectors, collections, api_keys, tenants CASCADE")
        )


@pytest.fixture
def api_tenant_auth(
    pg_api_session_factory: sessionmaker[Session],
) -> tuple[TenantRecord, IssuedApiKey]:
    """Create a real tenant + Bearer API key in PostgreSQL for API tests."""
    return bootstrap_tenant(
        f"col-api-{uuid.uuid4().hex[:8]}",
        "api-test-key",
        session_factory=pg_api_session_factory,
    )


@pytest.fixture
def collection_app(
    pg_api_session_factory: sessionmaker[Session],
    isolated_app_factory,
) -> Iterator[FastAPI]:
    """FastAPI app wired to the isolated PostgreSQL test session factory."""
    application = isolated_app_factory()

    def _override_get_db() -> Iterator[Session]:
        session = pg_api_session_factory()
        try:
            yield session
        finally:
            session.close()

    application.dependency_overrides[get_db] = _override_get_db
    application.dependency_overrides[get_auth_session_factory] = lambda: (
        pg_api_session_factory
    )
    application.dependency_overrides[get_readiness_session_factory] = lambda: (
        pg_api_session_factory
    )
    try:
        yield application
    finally:
        application.dependency_overrides.clear()


@pytest.fixture
def client(
    collection_app: FastAPI,
    api_tenant_auth: tuple[TenantRecord, IssuedApiKey],
) -> Iterator[TestClient]:
    """TestClient bound to collection_app with Bearer auth."""
    _, issued = api_tenant_auth
    with TestClient(collection_app) as test_client:
        test_client.headers.update(
            {"Authorization": f"Bearer {issued.full_key}"}
        )
        yield test_client


def test_create_collection_returns_201_and_persists(
    client: TestClient,
    pg_api_session_factory: sessionmaker[Session],
    api_tenant_auth: tuple[TenantRecord, IssuedApiKey],
):
    tenant, _ = api_tenant_auth
    response = client.post(
        "/collections",
        json={"name": "documents", "dimension": 1536},
    )

    assert response.status_code == 201
    payload = response.json()
    assert set(payload.keys()) == {"id", "name", "dimension", "created_at"}
    parsed_id = uuid.UUID(payload["id"])
    parsed_dt = datetime.fromisoformat(payload["created_at"])
    assert parsed_dt.tzinfo is not None
    assert payload["name"] == "documents"
    assert payload["dimension"] == 1536

    with pg_api_session_factory() as session:
        record = VectorRepository(
            session, tenant_id=tenant.id
        ).get_collection("documents")
        assert record is not None
        assert record.id == parsed_id
        assert record.name == "documents"
        assert record.dimension == 1536


@pytest.mark.parametrize(
    "bad_payload",
    [
        {"name": "", "dimension": 128},
        {"name": "   ", "dimension": 128},
        {"name": "docs", "dimension": 0},
        {"name": "docs", "dimension": -5},
        {"name": "docs", "dimension": True},
        {"name": "docs", "dimension": False},
        {"name": "docs", "dimension": 1.5},
        {"name": "docs", "dimension": "128"},
    ],
)
def test_create_collection_rejects_invalid_inputs_with_422(
    client: TestClient,
    bad_payload: dict[str, object],
):
    response = client.post("/collections", json=bad_payload)

    assert response.status_code == 422


def test_create_collection_duplicate_returns_409_without_overwrite(
    client: TestClient,
    pg_api_session_factory: sessionmaker[Session],
    api_tenant_auth: tuple[TenantRecord, IssuedApiKey],
):
    tenant, _ = api_tenant_auth
    first = client.post("/collections", json={"name": "docs", "dimension": 128})
    assert first.status_code == 201

    duplicate = client.post(
        "/collections",
        json={"name": "docs", "dimension": 256},
    )
    assert duplicate.status_code == 409
    assert "docs" in duplicate.json()["detail"]

    with pg_api_session_factory() as session:
        record = VectorRepository(
            session, tenant_id=tenant.id
        ).get_collection("docs")
        assert record is not None
        assert record.dimension == 128


def test_list_collections_empty_and_deterministic_order(
    client: TestClient,
    pg_api_engine: Engine,
):
    empty_resp = client.get("/collections")
    assert empty_resp.status_code == 200
    assert empty_resp.json() == {"items": []}

    assert client.post("/collections", json={"name": "zeta", "dimension": 3}).status_code == 201
    assert client.post("/collections", json={"name": "alpha", "dimension": 2}).status_code == 201
    assert client.post("/collections", json={"name": "mu", "dimension": 4}).status_code == 201

    executed_sql: list[str] = []

    def _capture_sql(
        _conn, _cursor, statement, _parameters, _context, _executemany
    ):
        executed_sql.append(statement)

    event.listen(pg_api_engine, "before_cursor_execute", _capture_sql)
    try:
        list_resp = client.get("/collections")
    finally:
        event.remove(pg_api_engine, "before_cursor_execute", _capture_sql)

    assert list_resp.status_code == 200
    items = list_resp.json()["items"]
    assert [item["name"] for item in items] == ["alpha", "mu", "zeta"]
    assert [item["dimension"] for item in items] == [2, 4, 3]
    for item in items:
        assert set(item.keys()) == {"id", "name", "dimension", "created_at"}
        uuid.UUID(item["id"])
        datetime.fromisoformat(item["created_at"])

    # One auth lookup query + one collections query; no N+1 queries.
    collection_queries = [sql for sql in executed_sql if "FROM collections" in sql]
    assert len(collection_queries) == 1
    assert len(executed_sql) == 2


def test_get_collection_by_name_and_missing_returns_404(client: TestClient):
    created = client.post(
        "/collections",
        json={"name": "embeddings", "dimension": 64},
    ).json()

    found = client.get("/collections/embeddings")
    assert found.status_code == 200
    assert found.json() == created

    missing = client.get("/collections/nonexistent")
    assert missing.status_code == 404

    blank = client.get("/collections/%20%20%20")
    assert blank.status_code == 422


def test_delete_collection_cascades_vectors_and_missing_returns_404(
    client: TestClient,
    pg_api_engine: Engine,
    pg_api_session_factory: sessionmaker[Session],
    api_tenant_auth: tuple[TenantRecord, IssuedApiKey],
):
    tenant, _ = api_tenant_auth
    missing = client.delete("/collections/nonexistent")
    assert missing.status_code == 404

    assert client.post("/collections", json={"name": "cascade_col", "dimension": 2}).status_code == 201

    with pg_api_session_factory() as session:
        VectorRepository(session, tenant_id=tenant.id).add_vectors(
            "cascade_col",
            [
                Vector("v1", (1.0, 2.0), {"tag": "a"}),
                Vector("v2", (3.0, 4.0), {"tag": "b"}),
            ],
        )

    executed_sql: list[str] = []

    def _capture_sql(
        _conn, _cursor, statement, _parameters, _context, _executemany
    ):
        executed_sql.append(statement)

    event.listen(pg_api_engine, "before_cursor_execute", _capture_sql)
    try:
        deleted = client.delete("/collections/cascade_col")
    finally:
        event.remove(pg_api_engine, "before_cursor_execute", _capture_sql)

    assert deleted.status_code == 204
    assert deleted.content == b""

    # Vectors deleted by PostgreSQL FK cascade, not manual per-vector deletes.
    assert not any("DELETE FROM vectors" in sql for sql in executed_sql)
    assert any("DELETE FROM collections" in sql for sql in executed_sql)

    with pg_api_engine.connect() as connection:
        col_count = connection.execute(
            text("SELECT COUNT(*) FROM collections")
        ).scalar_one()
        vec_count = connection.execute(
            text("SELECT COUNT(*) FROM vectors")
        ).scalar_one()
        assert col_count == 0
        assert vec_count == 0


def test_failed_delete_rolls_back_and_hides_internal_db_errors(
    pg_api_session_factory: sessionmaker[Session],
    api_tenant_auth: tuple[TenantRecord, IssuedApiKey],
    isolated_app_factory,
):
    tenant, issued = api_tenant_auth
    with pg_api_session_factory() as session:
        repo = VectorRepository(session, tenant_id=tenant.id)
        repo.create_collection("protected", 2)
        repo.add_vector("protected", Vector("v1", (1.0, 2.0)))

    application = isolated_app_factory()
    wrapped_sessions: list[Session] = []

    def _failing_commit_session() -> Iterator[Session]:
        session = pg_api_session_factory()
        wrapped_sessions.append(session)

        def fail_commit() -> None:
            raise OperationalError(
                "DELETE FROM collections",
                {},
                Exception(
                    "postgresql+psycopg://admin:top_secret@db.internal:5435/prod"
                ),
            )

        session.commit = fail_commit  # type: ignore[method-assign]
        try:
            yield session
        finally:
            session.close()

    application.dependency_overrides[get_db] = _failing_commit_session
    application.dependency_overrides[get_auth_session_factory] = lambda: (
        pg_api_session_factory
    )
    try:
        with TestClient(application) as test_client:
            resp = test_client.delete(
                "/collections/protected",
                headers={"Authorization": f"Bearer {issued.full_key}"},
            )
    finally:
        application.dependency_overrides.clear()

    assert resp.status_code == 500
    assert resp.json() == {"detail": "Internal storage error"}
    assert "top_secret" not in resp.text
    assert "postgresql+psycopg" not in resp.text
    assert "DELETE FROM collections" not in resp.text

    with pg_api_session_factory() as session:
        repo = VectorRepository(session, tenant_id=tenant.id)
        assert repo.get_collection("protected") is not None
        assert repo.get_vector("protected", "v1") is not None


def test_routes_reuse_shared_session_and_service_never_closes_session(
    pg_api_session_factory: sessionmaker[Session],
    api_tenant_auth: tuple[TenantRecord, IssuedApiKey],
    monkeypatch,
):
    tenant, _ = api_tenant_auth
    def fail_engine_creation(*_args, **_kwargs):
        raise AssertionError("Routes must not construct independent engines")

    monkeypatch.setattr(session_module, "create_db_engine", fail_engine_creation)
    monkeypatch.setattr(session_module, "get_default_engine", fail_engine_creation)
    monkeypatch.setattr(
        session_module, "get_default_session_factory", fail_engine_creation
    )

    session = pg_api_session_factory()
    close_calls = 0
    commit_calls = 0
    orig_close = session.close
    orig_commit = session.commit

    def tracked_close() -> None:
        nonlocal close_calls
        close_calls += 1
        orig_close()

    def tracked_commit() -> None:
        nonlocal commit_calls
        commit_calls += 1
        orig_commit()

    session.close = tracked_close  # type: ignore[method-assign]
    session.commit = tracked_commit  # type: ignore[method-assign]

    try:
        service = CollectionService(session, tenant_id=tenant.id)
        created = service.create_collection("svc_test", 3)
        assert close_calls == 0
        assert commit_calls == 1

        listed = service.list_collections()
        fetched = service.get_collection("svc_test")
        assert [c.id for c in listed] == [created.id]
        assert fetched.id == created.id
        # Reads do not commit and service never closes caller/request session.
        assert commit_calls == 1
        assert close_calls == 0
    finally:
        orig_close()


def test_create_collection_rollback_on_sqlalchemy_error_in_service(
    pg_api_session_factory: sessionmaker[Session],
    api_tenant_auth: tuple[TenantRecord, IssuedApiKey],
    isolated_app_factory,
):
    tenant, issued = api_tenant_auth
    session = pg_api_session_factory()
    rollback_calls = 0
    orig_rollback = session.rollback

    def tracked_rollback() -> None:
        nonlocal rollback_calls
        rollback_calls += 1
        orig_rollback()

    def fail_commit() -> None:
        raise OperationalError("COMMIT", {}, Exception("disk full"))

    session.rollback = tracked_rollback  # type: ignore[method-assign]
    session.commit = fail_commit  # type: ignore[method-assign]

    application = isolated_app_factory()

    def _override():
        try:
            yield session
        finally:
            session.close()

    application.dependency_overrides[get_db] = _override
    application.dependency_overrides[get_auth_session_factory] = lambda: (
        pg_api_session_factory
    )
    try:
        with TestClient(application) as test_client:
            resp = test_client.post(
                "/collections",
                json={"name": "rolled_back", "dimension": 4},
                headers={"Authorization": f"Bearer {issued.full_key}"},
            )
    finally:
        application.dependency_overrides.clear()

    assert resp.status_code == 500
    assert resp.json() == {"detail": "Internal storage error"}
    assert rollback_calls == 1

    with pg_api_session_factory() as check_session:
        assert (
            VectorRepository(
                check_session, tenant_id=tenant.id
            ).get_collection("rolled_back")
            is None
        )


def test_openapi_schema_documents_collections_and_health(client: TestClient):
    openapi_resp = client.get("/openapi.json")
    docs_resp = client.get("/docs")

    assert openapi_resp.status_code == 200
    assert docs_resp.status_code == 200
    assert "Swagger UI" in docs_resp.text

    schema = openapi_resp.json()
    paths = schema["paths"]
    assert "/health" in paths
    assert "/health/ready" in paths
    assert "/collections" in paths
    assert "/collections/{collection_name}" in paths

    assert set(paths["/collections"].keys()) == {"get", "post"}
    assert set(paths["/collections/{collection_name}"].keys()) == {"get", "delete"}

    post_responses = paths["/collections"]["post"]["responses"]
    assert {"201", "409", "422", "500"}.issubset(post_responses.keys())

    delete_responses = paths["/collections/{collection_name}"]["delete"][
        "responses"
    ]
    assert {"204", "404", "422", "500"}.issubset(delete_responses.keys())

    components = schema["components"]["schemas"]
    assert "CollectionCreateRequest" in components
    assert "CollectionResponse" in components
    assert "CollectionListResponse" in components

    assert client.get("/health").status_code == 200
    assert client.get("/health/ready").status_code == 200
