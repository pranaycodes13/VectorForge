import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic.config import Config
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

import app.database.session as session_module
from alembic import command
from app.api.dependencies import (
    get_auth_session_factory,
    get_db,
    get_readiness_session_factory,
)
from app.api.schemas.vectors import MAX_VECTOR_BATCH_SIZE
from app.core.exceptions import StorageError
from app.core.vector import Vector
from app.database.models import TenantRecord
from app.database.session import (
    create_db_engine,
    create_session_factory,
)
from app.security.api_keys import IssuedApiKey
from app.services.vector_service import VectorService
from app.storage.repository import VectorRepository
from scripts.bootstrap_tenant import bootstrap_tenant
from tests.isolation import get_validated_test_database_url

_BACKEND_DIR = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def pg_vec_engine() -> Iterator[Engine]:
    """Create a migrated PostgreSQL engine for vector API tests."""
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
def pg_vec_session_factory(pg_vec_engine: Engine) -> sessionmaker[Session]:
    """Provide a session factory bound to the PostgreSQL test database."""
    return create_session_factory(pg_vec_engine)


@pytest.fixture(autouse=True)
def clean_vec_tables(pg_vec_engine: Engine) -> None:
    """Reset PostgreSQL tables between vector API tests."""
    with pg_vec_engine.begin() as connection:
        connection.execute(
            text("TRUNCATE TABLE vectors, collections, api_keys, tenants CASCADE")
        )


@pytest.fixture
def vec_tenant_auth(
    pg_vec_session_factory: sessionmaker[Session],
) -> tuple[TenantRecord, IssuedApiKey]:
    """Create a real tenant + Bearer API key for vector API tests."""
    return bootstrap_tenant(
        f"vec-api-{uuid.uuid4().hex[:8]}",
        "vec-test-key",
        session_factory=pg_vec_session_factory,
    )


@pytest.fixture
def vector_app(
    pg_vec_session_factory: sessionmaker[Session],
    isolated_app_factory,
) -> Iterator[FastAPI]:
    """FastAPI app wired to the isolated PostgreSQL test session factory."""
    application = isolated_app_factory()

    def _override_get_db() -> Iterator[Session]:
        session = pg_vec_session_factory()
        try:
            yield session
        finally:
            session.close()

    application.dependency_overrides[get_db] = _override_get_db
    application.dependency_overrides[get_auth_session_factory] = lambda: (
        pg_vec_session_factory
    )
    application.dependency_overrides[get_readiness_session_factory] = lambda: (
        pg_vec_session_factory
    )
    try:
        yield application
    finally:
        application.dependency_overrides.clear()


@pytest.fixture
def client(
    vector_app: FastAPI,
    vec_tenant_auth: tuple[TenantRecord, IssuedApiKey],
) -> Iterator[TestClient]:
    """TestClient bound to vector_app with Bearer auth."""
    _, issued = vec_tenant_auth
    with TestClient(vector_app) as test_client:
        test_client.headers.update(
            {"Authorization": f"Bearer {issued.full_key}"}
        )
        yield test_client


def _create_collection(
    client: TestClient, name: str = "docs", dimension: int = 3
) -> None:
    resp = client.post(
        "/collections", json={"name": name, "dimension": dimension}
    )
    assert resp.status_code == 201


def test_add_single_vector_returns_201_and_persists(
    client: TestClient,
    pg_vec_session_factory: sessionmaker[Session],
    vec_tenant_auth: tuple[TenantRecord, IssuedApiKey],
):
    tenant, _ = vec_tenant_auth
    _create_collection(client, "docs", 3)

    resp = client.post(
        "/collections/docs/vectors",
        json={
            "vector_id": "document-001",
            "values": [0.12, 0.45, 0.87],
            "metadata": {
                "source": "report.pdf",
                "page": 4,
                "category": "research",
            },
        },
    )

    import numpy as np

    expected_values = [float(np.float32(v)) for v in (0.12, 0.45, 0.87)]
    assert resp.status_code == 201
    assert resp.json() == {
        "vector_id": "document-001",
        "values": expected_values,
        "metadata": {
            "source": "report.pdf",
            "page": 4,
            "category": "research",
        },
    }

    with pg_vec_session_factory() as session:
        stored = VectorRepository(session, tenant_id=tenant.id).get_vector(
            "docs", "document-001"
        )
        assert stored is not None
        assert stored.values == tuple(expected_values)
        assert stored.metadata == {
            "source": "report.pdf",
            "page": 4,
            "category": "research",
        }


def test_add_single_vector_duplicate_returns_409_without_overwrite(
    client: TestClient,
    pg_vec_session_factory: sessionmaker[Session],
    vec_tenant_auth: tuple[TenantRecord, IssuedApiKey],
):
    tenant, _ = vec_tenant_auth
    _create_collection(client, "docs", 2)
    assert (
        client.post(
            "/collections/docs/vectors",
            json={"vector_id": "v1", "values": [1.0, 2.0], "metadata": {"v": 1}},
        ).status_code
        == 201
    )

    dup = client.post(
        "/collections/docs/vectors",
        json={"vector_id": "v1", "values": [9.0, 9.0], "metadata": {"v": 2}},
    )
    assert dup.status_code == 409
    assert "v1" in dup.json()["detail"]

    with pg_vec_session_factory() as session:
        stored = VectorRepository(session, tenant_id=tenant.id).get_vector(
            "docs", "v1"
        )
        assert stored == Vector("v1", (1.0, 2.0), {"v": 1})


def test_add_single_vector_missing_collection_and_dimension_mismatch(
    client: TestClient,
):
    missing = client.post(
        "/collections/missing/vectors",
        json={"vector_id": "v1", "values": [1.0, 2.0]},
    )
    assert missing.status_code == 404

    _create_collection(client, "docs", 3)
    wrong_dim = client.post(
        "/collections/docs/vectors",
        json={"vector_id": "v1", "values": [1.0, 2.0]},
    )
    assert wrong_dim.status_code == 422


@pytest.mark.parametrize(
    "bad_payload",
    [
        {"vector_id": "", "values": [1.0, 2.0]},
        {"vector_id": "   ", "values": [1.0, 2.0]},
        {"vector_id": "v1", "values": []},
        {"vector_id": "v1", "values": "123"},
        {"vector_id": "v1", "values": 123},
        {"vector_id": "v1", "values": [True, 1.0]},
        {"vector_id": "v1", "values": [False, 1.0]},
        {"vector_id": "v1", "values": ["1.0", 2.0]},
        {"vector_id": "v1", "values": [1.0, 2.0], "metadata": ["bad"]},
        {"vector_id": "v1", "values": [1.0, 2.0], "metadata": None},
    ],
)
def test_add_single_vector_rejects_malformed_inputs_with_422(
    client: TestClient,
    bad_payload: dict[str, object],
):
    _create_collection(client, "docs", 2)

    resp = client.post("/collections/docs/vectors", json=bad_payload)
    assert resp.status_code == 422


@pytest.mark.parametrize(
    "raw_json",
    [
        b'{"vector_id": "v1", "values": [NaN, 1.0]}',
        b'{"vector_id": "v1", "values": [Infinity, 1.0]}',
        b'{"vector_id": "v1", "values": [-Infinity, 1.0]}',
    ],
)
def test_add_single_vector_rejects_non_finite_json_numbers(
    client: TestClient,
    raw_json: bytes,
):
    _create_collection(client, "docs", 2)

    resp = client.post(
        "/collections/docs/vectors",
        content=raw_json,
        headers={"Content-Type": "application/json"},
    )
    assert resp.status_code == 422


def test_bulk_insert_persists_all_vectors_and_returns_count(
    client: TestClient,
    pg_vec_session_factory: sessionmaker[Session],
    vec_tenant_auth: tuple[TenantRecord, IssuedApiKey],
):
    tenant, _ = vec_tenant_auth
    _create_collection(client, "docs", 3)

    resp = client.post(
        "/collections/docs/vectors/batch",
        json={
            "vectors": [
                {
                    "vector_id": "document-001",
                    "values": [0.12, 0.45, 0.87],
                    "metadata": {"source": "a.pdf"},
                },
                {
                    "vector_id": "document-002",
                    "values": [0.21, 0.32, 0.91],
                    "metadata": {"source": "b.pdf"},
                },
            ]
        },
    )

    assert resp.status_code == 201
    data = resp.json()
    assert data["inserted_count"] == 2
    assert len(data["vectors"]) == 2
    assert [v["vector_id"] for v in data["vectors"]] == [
        "document-001",
        "document-002",
    ]

    with pg_vec_session_factory() as session:
        repo = VectorRepository(session, tenant_id=tenant.id)
        assert repo.count_vectors("docs") == 2
        assert repo.get_vector("docs", "document-001") is not None
        assert repo.get_vector("docs", "document-002") is not None


def test_bulk_insert_enforces_empty_and_max_batch_size(client: TestClient):
    _create_collection(client, "docs", 2)

    empty_resp = client.post(
        "/collections/docs/vectors/batch",
        json={"vectors": []},
    )
    assert empty_resp.status_code == 422

    too_many = [
        {"vector_id": f"v{i}", "values": [float(i), 1.0]}
        for i in range(MAX_VECTOR_BATCH_SIZE + 1)
    ]
    oversized_resp = client.post(
        "/collections/docs/vectors/batch",
        json={"vectors": too_many},
    )
    assert oversized_resp.status_code == 422

    exact_max = too_many[:MAX_VECTOR_BATCH_SIZE]
    max_ok_resp = client.post(
        "/collections/docs/vectors/batch",
        json={"vectors": exact_max},
    )
    assert max_ok_resp.status_code == 201
    assert max_ok_resp.json()["inserted_count"] == MAX_VECTOR_BATCH_SIZE


def test_bulk_insert_atomic_on_conflicts_and_dimension_mismatch(
    client: TestClient,
    pg_vec_session_factory: sessionmaker[Session],
    vec_tenant_auth: tuple[TenantRecord, IssuedApiKey],
):
    tenant, _ = vec_tenant_auth
    _create_collection(client, "docs", 2)
    assert (
        client.post(
            "/collections/docs/vectors",
            json={"vector_id": "existing", "values": [1.0, 1.0]},
        ).status_code
        == 201
    )

    # 1. Duplicate IDs within request -> 409, no partial inserts
    in_batch_dup = client.post(
        "/collections/docs/vectors/batch",
        json={
            "vectors": [
                {"vector_id": "new_1", "values": [2.0, 2.0]},
                {"vector_id": "new_1", "values": [3.0, 3.0]},
            ]
        },
    )
    assert in_batch_dup.status_code == 409

    # 2. Conflict with existing ID -> 409, no partial inserts
    existing_dup = client.post(
        "/collections/docs/vectors/batch",
        json={
            "vectors": [
                {"vector_id": "new_2", "values": [2.0, 2.0]},
                {"vector_id": "existing", "values": [3.0, 3.0]},
            ]
        },
    )
    assert existing_dup.status_code == 409

    # 3. Dimension mismatch on second item -> 422, entire batch rolled back
    dim_err = client.post(
        "/collections/docs/vectors/batch",
        json={
            "vectors": [
                {"vector_id": "new_3", "values": [2.0, 2.0]},
                {"vector_id": "bad_dim", "values": [1.0, 2.0, 3.0]},
            ]
        },
    )
    assert dim_err.status_code == 422

    # 4. Missing collection -> 404
    missing_col = client.post(
        "/collections/missing/vectors/batch",
        json={"vectors": [{"vector_id": "new_4", "values": [2.0, 2.0]}]},
    )
    assert missing_col.status_code == 404

    with pg_vec_session_factory() as session:
        repo = VectorRepository(session, tenant_id=tenant.id)
        assert [v.id for v in repo.list_vectors("docs")] == ["existing"]


def test_get_vector_respects_collection_isolation_and_missing_returns_404(
    client: TestClient,
):
    _create_collection(client, "col_a", 2)
    _create_collection(client, "col_b", 2)

    client.post(
        "/collections/col_a/vectors",
        json={
            "vector_id": "shared",
            "values": [1.0, 2.0],
            "metadata": {"col": "a"},
        },
    )
    client.post(
        "/collections/col_b/vectors",
        json={
            "vector_id": "shared",
            "values": [9.0, 8.0],
            "metadata": {"col": "b"},
        },
    )
    client.post(
        "/collections/col_b/vectors",
        json={
            "vector_id": "only_b",
            "values": [5.0, 6.0],
            "metadata": {"col": "b"},
        },
    )

    resp_a = client.get("/collections/col_a/vectors/shared")
    assert resp_a.status_code == 200
    assert resp_a.json() == {
        "vector_id": "shared",
        "values": [1.0, 2.0],
        "metadata": {"col": "a"},
    }

    resp_b = client.get("/collections/col_b/vectors/shared")
    assert resp_b.status_code == 200
    assert resp_b.json()["metadata"] == {"col": "b"}

    # Vector in col_b must not be accessible from col_a
    assert client.get("/collections/col_a/vectors/only_b").status_code == 404
    assert client.get("/collections/col_a/vectors/missing").status_code == 404
    assert client.get("/collections/missing/vectors/shared").status_code == 404


def test_delete_vector_returns_204_and_preserves_other_vectors(
    client: TestClient,
    pg_vec_session_factory: sessionmaker[Session],
    vec_tenant_auth: tuple[TenantRecord, IssuedApiKey],
):
    tenant, _ = vec_tenant_auth
    _create_collection(client, "col_a", 2)
    _create_collection(client, "col_b", 2)

    client.post(
        "/collections/col_a/vectors/batch",
        json={
            "vectors": [
                {"vector_id": "v1", "values": [1.0, 2.0]},
                {"vector_id": "v2", "values": [3.0, 4.0]},
            ]
        },
    )
    client.post(
        "/collections/col_b/vectors",
        json={"vector_id": "v1", "values": [7.0, 8.0]},
    )

    deleted = client.delete("/collections/col_a/vectors/v1")
    assert deleted.status_code == 204
    assert deleted.content == b""

    assert client.get("/collections/col_a/vectors/v1").status_code == 404
    assert client.delete("/collections/col_a/vectors/v1").status_code == 404
    assert client.delete("/collections/missing/vectors/v1").status_code == 404

    # Other vectors and same ID in col_b are intact.
    assert client.get("/collections/col_a/vectors/v2").status_code == 200
    assert client.get("/collections/col_b/vectors/v1").status_code == 200

    with pg_vec_session_factory() as session:
        repo = VectorRepository(session, tenant_id=tenant.id)
        assert [v.id for v in repo.list_vectors("col_a")] == ["v2"]
        assert [v.id for v in repo.list_vectors("col_b")] == ["v1"]


@pytest.mark.parametrize(
    ("method", "path", "payload"),
    [
        ("post", "/collections/docs/vectors", {"vector_id": "v2", "values": [1.0, 2.0]}),
        (
            "post",
            "/collections/docs/vectors/batch",
            {"vectors": [{"vector_id": "v3", "values": [1.0, 2.0]}]},
        ),
        ("delete", "/collections/docs/vectors/v1", None),
    ],
)
def test_write_errors_roll_back_and_hide_internal_db_details(
    pg_vec_session_factory: sessionmaker[Session],
    vec_tenant_auth: tuple[TenantRecord, IssuedApiKey],
    isolated_app_factory,
    method: str,
    path: str,
    payload: dict[str, object] | None,
):
    tenant, issued = vec_tenant_auth
    with pg_vec_session_factory() as session:
        repo = VectorRepository(session, tenant_id=tenant.id)
        repo.create_collection("docs", 2)
        repo.add_vector("docs", Vector("v1", (1.0, 2.0)))

    session = pg_vec_session_factory()
    rollback_calls = 0
    orig_rollback = session.rollback

    def tracked_rollback() -> None:
        nonlocal rollback_calls
        rollback_calls += 1
        orig_rollback()

    def fail_commit() -> None:
        raise OperationalError(
            "COMMIT",
            {},
            Exception(
                "postgresql+psycopg://admin:secret_pw@db.internal:5435/prod"
            ),
        )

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
        pg_vec_session_factory
    )
    try:
        with TestClient(application) as test_client:
            auth_headers = {"Authorization": f"Bearer {issued.full_key}"}
            if payload is None:
                resp = getattr(test_client, method)(path, headers=auth_headers)
            else:
                resp = getattr(test_client, method)(
                    path, json=payload, headers=auth_headers
                )
    finally:
        application.dependency_overrides.clear()

    assert resp.status_code == 500
    assert resp.json() == {"detail": "Internal storage error"}
    assert "secret_pw" not in resp.text
    assert "postgresql+psycopg" not in resp.text
    assert "OperationalError" not in resp.text
    assert rollback_calls == 1

    with pg_vec_session_factory() as check_session:
        stored = VectorRepository(
            check_session, tenant_id=tenant.id
        ).list_vectors("docs")
        assert [v.id for v in stored] == ["v1"]


def test_vector_service_reuses_session_and_preserves_cause(
    pg_vec_session_factory: sessionmaker[Session],
    vec_tenant_auth: tuple[TenantRecord, IssuedApiKey],
    monkeypatch,
):
    tenant, _ = vec_tenant_auth
    def fail_engine_creation(*_args, **_kwargs):
        raise AssertionError("VectorService must not create engines")

    monkeypatch.setattr(session_module, "create_db_engine", fail_engine_creation)
    monkeypatch.setattr(session_module, "get_default_engine", fail_engine_creation)
    monkeypatch.setattr(
        session_module, "get_default_session_factory", fail_engine_creation
    )

    with pg_vec_session_factory() as setup_session:
        VectorRepository(setup_session, tenant_id=tenant.id).create_collection(
            "svc", 2
        )

    session = pg_vec_session_factory()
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
        service = VectorService(session, tenant_id=tenant.id)
        service.add_vector("svc", Vector("v1", (1.0, 2.0)))
        assert commit_calls == 1
        assert close_calls == 0

        loaded = service.get_vector("svc", "v1")
        assert loaded.id == "v1"
        # Reads do not commit and service does not close request session.
        assert commit_calls == 1
        assert close_calls == 0

        orig_err = OperationalError("COMMIT", {}, Exception("conn drop"))
        session.commit = lambda: (_ for _ in ()).throw(orig_err)  # type: ignore[method-assign]
        with pytest.raises(StorageError) as exc_info:
            service.add_vector("svc", Vector("v2", (3.0, 4.0)))
        assert exc_info.value.__cause__ is orig_err
    finally:
        orig_close()


def test_openapi_documents_vector_endpoints_and_existing_routes_work(
    client: TestClient,
):
    openapi_resp = client.get("/openapi.json")
    docs_resp = client.get("/docs")

    assert openapi_resp.status_code == 200
    assert docs_resp.status_code == 200
    assert "Swagger UI" in docs_resp.text

    schema = openapi_resp.json()
    paths = schema["paths"]
    base_path = "/collections/{collection_name}/vectors"
    batch_path = "/collections/{collection_name}/vectors/batch"
    item_path = "/collections/{collection_name}/vectors/{vector_id}"

    assert base_path in paths
    assert batch_path in paths
    assert item_path in paths

    assert set(paths[base_path].keys()) == {"post"}
    assert set(paths[batch_path].keys()) == {"post"}
    assert set(paths[item_path].keys()) == {"get", "delete"}

    assert {"201", "404", "409", "422", "500"}.issubset(
        paths[base_path]["post"]["responses"].keys()
    )
    assert {"201", "404", "409", "422", "500"}.issubset(
        paths[batch_path]["post"]["responses"].keys()
    )
    assert {"200", "404", "422", "500"}.issubset(
        paths[item_path]["get"]["responses"].keys()
    )
    assert {"204", "404", "422", "500"}.issubset(
        paths[item_path]["delete"]["responses"].keys()
    )

    schemas = schema["components"]["schemas"]
    assert "VectorCreateRequest" in schemas
    assert "VectorBatchCreateRequest" in schemas
    assert "VectorResponse" in schemas
    assert "VectorBatchCreateResponse" in schemas

    # Existing health and collection routes still work.
    assert client.get("/health").status_code == 200
    assert client.get("/health/ready").status_code == 200
    assert client.post("/collections", json={"name": "ok", "dimension": 2}).status_code == 201
    assert client.get("/collections").status_code == 200
