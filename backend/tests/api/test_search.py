import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic.config import Config
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine, event, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

import app.api.dependencies as deps_module
import app.database.session as session_module
from alembic import command
from app.api.dependencies import (
    get_auth_session_factory,
    get_current_tenant,
    get_db,
    get_readiness_session_factory,
    get_vector_search_service,
)
from app.api.schemas.search import MAX_SEARCH_BATCH_SIZE, MAX_SEARCH_K
from app.core.exceptions import StorageError, UnsupportedMetricError
from app.core.vector import Vector
from app.database.models import TenantRecord
from app.database.session import (
    create_db_engine,
    create_session_factory,
)
from app.indexing import BruteForceIndex
from app.security.api_keys import IssuedApiKey
from app.security.models import AuthenticatedTenant
from app.services.search_service import VectorSearchService
from app.storage.repository import VectorRepository
from scripts.bootstrap_tenant import bootstrap_tenant
from tests.isolation import get_validated_test_database_url

_BACKEND_DIR = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def pg_search_engine() -> Iterator[Engine]:
    """Create a migrated PostgreSQL engine for search API tests."""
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
def pg_search_session_factory(
    pg_search_engine: Engine,
) -> sessionmaker[Session]:
    """Provide a session factory bound to the PostgreSQL test database."""
    return create_session_factory(pg_search_engine)


@pytest.fixture(autouse=True)
def clean_search_tables(pg_search_engine: Engine) -> None:
    """Reset PostgreSQL tables between search API tests."""
    with pg_search_engine.begin() as connection:
        connection.execute(
            text("TRUNCATE TABLE vectors, collections, api_keys, tenants CASCADE")
        )


@pytest.fixture
def search_tenant_auth(
    pg_search_session_factory: sessionmaker[Session],
) -> tuple[TenantRecord, IssuedApiKey]:
    """Create a real tenant + Bearer API key for search API tests."""
    return bootstrap_tenant(
        f"search-api-{uuid.uuid4().hex[:8]}",
        "search-test-key",
        session_factory=pg_search_session_factory,
    )


@pytest.fixture
def search_app(
    pg_search_session_factory: sessionmaker[Session],
    isolated_app_factory,
) -> Iterator[FastAPI]:
    """FastAPI app wired to the isolated PostgreSQL test database."""
    application = isolated_app_factory()

    def _override_get_db() -> Iterator[Session]:
        session = pg_search_session_factory()
        try:
            yield session
        finally:
            session.close()

    def _override_search_service() -> VectorSearchService:
        return VectorSearchService(pg_search_session_factory)

    application.dependency_overrides[get_db] = _override_get_db
    application.dependency_overrides[get_auth_session_factory] = lambda: (
        pg_search_session_factory
    )
    application.dependency_overrides[get_readiness_session_factory] = lambda: (
        pg_search_session_factory
    )
    application.dependency_overrides[get_vector_search_service] = (
        _override_search_service
    )
    try:
        yield application
    finally:
        application.dependency_overrides.clear()


@pytest.fixture
def client(
    search_app: FastAPI,
    search_tenant_auth: tuple[TenantRecord, IssuedApiKey],
) -> Iterator[TestClient]:
    """TestClient bound to search_app with Bearer auth."""
    _, issued = search_tenant_auth
    with TestClient(search_app) as test_client:
        test_client.headers.update(
            {"Authorization": f"Bearer {issued.full_key}"}
        )
        yield test_client


def _seed_collection(
    client: TestClient,
    name: str,
    dimension: int,
    vectors: list[dict[str, object]],
) -> None:
    assert (
        client.post(
            "/collections", json={"name": name, "dimension": dimension}
        ).status_code
        == 201
    )
    if vectors:
        assert (
            client.post(
                f"/collections/{name}/vectors/batch",
                json={"vectors": vectors},
            ).status_code
            == 201
        )


def test_search_default_request_and_all_metrics_match_brute_force(
    client: TestClient,
):
    raw_vectors = [
        {"vector_id": "v1", "values": [1.0, 0.0, 0.0], "metadata": {"t": "a"}},
        {"vector_id": "v2", "values": [0.0, 1.0, 0.0], "metadata": {"t": "b"}},
        {"vector_id": "v3", "values": [2.0, 1.0, 0.0], "metadata": {"t": "c"}},
        {"vector_id": "v4", "values": [-1.0, 0.0, 0.0], "metadata": {"t": "d"}},
    ]
    _seed_collection(client, "docs", 3, raw_vectors)

    index = BruteForceIndex()
    index.add_many(
        [
            Vector(
                str(item["vector_id"]),
                tuple(item["values"]),  # type: ignore[arg-type]
                dict(item["metadata"]),  # type: ignore[arg-type]
            )
            for item in raw_vectors
        ]
    )

    # Default request (k=5, metric="cosine", batch_size=1000)
    default_resp = client.post(
        "/collections/docs/search",
        json={"query": [1.0, 0.5, 0.0]},
    )
    assert default_resp.status_code == 200
    body = default_resp.json()
    assert body["collection_name"] == "docs"
    assert body["metric"] == "cosine"
    assert body["k"] == 5
    assert body["returned_count"] == 4

    for metric in ("cosine", "euclidean", "manhattan"):
        resp = client.post(
            "/collections/docs/search",
            json={"query": [1.0, 0.5, 0.0], "k": 3, "metric": metric},
        )
        assert resp.status_code == 200
        payload = resp.json()
        expected = index.search([1.0, 0.5, 0.0], k=3, metric=metric)

        assert payload["collection_name"] == "docs"
        assert payload["metric"] == metric
        assert payload["k"] == 3
        assert payload["returned_count"] == len(payload["results"]) == 3
        assert [r["vector_id"] for r in payload["results"]] == [
            r.vector_id for r in expected
        ]
        for got, exp in zip(payload["results"], expected):
            assert set(got.keys()) == {"vector_id", "distance", "metadata"}
            assert got["distance"] == pytest.approx(exp.distance)
            assert got["metadata"] == dict(exp.metadata)


def test_search_empty_collection_and_missing_collection(client: TestClient):
    _seed_collection(client, "empty_col", 3, [])

    empty_resp = client.post(
        "/collections/empty_col/search",
        json={"query": [1.0, 2.0, 3.0], "k": 5, "metric": "cosine"},
    )
    assert empty_resp.status_code == 200
    assert empty_resp.json() == {
        "collection_name": "empty_col",
        "metric": "cosine",
        "k": 5,
        "returned_count": 0,
        "results": [],
    }

    missing_resp = client.post(
        "/collections/missing/search",
        json={"query": [1.0, 2.0, 3.0]},
    )
    assert missing_resp.status_code == 404


def test_search_k_variants_ties_across_batches_and_read_only_db(
    client: TestClient,
    pg_search_engine: Engine,
    pg_search_session_factory: sessionmaker[Session],
    search_tenant_auth: tuple[TenantRecord, IssuedApiKey],
):
    tenant, _ = search_tenant_auth
    raw_vectors = [
        {"vector_id": "d", "values": [0.0, 1.0], "metadata": {"r": 4}},
        {"vector_id": "b", "values": [1.0, 0.0], "metadata": {"r": 2}},
        {"vector_id": "a", "values": [-1.0, 0.0], "metadata": {"r": 1}},
        {"vector_id": "c", "values": [0.0, -1.0], "metadata": {"r": 3}},
        {"vector_id": "e", "values": [3.0, 4.0], "metadata": {"r": 5}},
        {"vector_id": "f", "values": [6.0, 8.0], "metadata": {"r": 6}},
        {"vector_id": "g", "values": [9.0, 12.0], "metadata": {"r": 7}},
    ]
    _seed_collection(client, "batched", 2, raw_vectors)

    index = BruteForceIndex()
    index.add_many(
        [
            Vector(
                str(item["vector_id"]),
                tuple(item["values"]),  # type: ignore[arg-type]
                dict(item["metadata"]),  # type: ignore[arg-type]
            )
            for item in raw_vectors
        ]
    )

    executed_sql: list[str] = []

    def _capture_sql(
        _conn, _cursor, statement, _parameters, _context, _executemany
    ):
        executed_sql.append(statement)

    event.listen(pg_search_engine, "before_cursor_execute", _capture_sql)
    try:
        for k in (2, 7, 20):
            resp = client.post(
                "/collections/batched/search",
                json={
                    "query": [0.0, 0.0],
                    "k": k,
                    "metric": "euclidean",
                    "batch_size": 2,
                },
            )
            assert resp.status_code == 200
            data = resp.json()
            expected = index.search([0.0, 0.0], k=k, metric="euclidean")
            assert data["returned_count"] == len(expected)
            assert [r["vector_id"] for r in data["results"]] == [
                r.vector_id for r in expected
            ]
    finally:
        event.remove(pg_search_engine, "before_cursor_execute", _capture_sql)

    assert not any(
        sql.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE"))
        for sql in executed_sql
    )

    with pg_search_session_factory() as session:
        assert VectorRepository(session, tenant_id=tenant.id).count_vectors("batched") == 7


@pytest.mark.parametrize(
    "bad_payload",
    [
        {"query": []},
        {"query": "123"},
        {"query": 123},
        {"query": [True, 1.0]},
        {"query": [False, 1.0]},
        {"query": ["1.0", 2.0]},
        {"query": [1.0, 2.0], "metric": "dot"},
        {"query": [1.0, 2.0], "metric": ""},
        {"query": [1.0, 2.0], "metric": 123},
        {"query": [1.0, 2.0], "k": 0},
        {"query": [1.0, 2.0], "k": -1},
        {"query": [1.0, 2.0], "k": True},
        {"query": [1.0, 2.0], "k": False},
        {"query": [1.0, 2.0], "k": 1.5},
        {"query": [1.0, 2.0], "k": "2"},
        {"query": [1.0, 2.0], "k": MAX_SEARCH_K + 1},
        {"query": [1.0, 2.0], "batch_size": 0},
        {"query": [1.0, 2.0], "batch_size": -5},
        {"query": [1.0, 2.0], "batch_size": True},
        {"query": [1.0, 2.0], "batch_size": False},
        {"query": [1.0, 2.0], "batch_size": 1.5},
        {"query": [1.0, 2.0], "batch_size": "10"},
        {"query": [1.0, 2.0], "batch_size": MAX_SEARCH_BATCH_SIZE + 1},
    ],
)
def test_search_rejects_invalid_request_parameters_with_422(
    client: TestClient,
    bad_payload: dict[str, object],
):
    _seed_collection(client, "docs", 2, [])

    resp = client.post("/collections/docs/search", json=bad_payload)
    assert resp.status_code == 422


@pytest.mark.parametrize(
    "raw_json",
    [
        b'{"query": [NaN, 1.0]}',
        b'{"query": [Infinity, 1.0]}',
        b'{"query": [-Infinity, 1.0]}',
    ],
)
def test_search_rejects_non_finite_json_query_with_422(
    client: TestClient,
    raw_json: bytes,
):
    _seed_collection(client, "docs", 2, [])

    resp = client.post(
        "/collections/docs/search",
        content=raw_json,
        headers={"Content-Type": "application/json"},
    )
    assert resp.status_code == 422


def test_search_dimension_mismatch_and_zero_cosine_return_422(
    client: TestClient,
):
    _seed_collection(client, "empty_3d", 3, [])
    _seed_collection(
        client,
        "pop_2d",
        2,
        [{"vector_id": "v1", "values": [1.0, 2.0]}],
    )

    assert (
        client.post(
            "/collections/empty_3d/search",
            json={"query": [1.0, 2.0]},
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/collections/pop_2d/search",
            json={"query": [1.0, 2.0, 3.0]},
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/collections/empty_3d/search",
            json={"query": [0.0, 0.0, 0.0], "metric": "cosine"},
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/collections/pop_2d/search",
            json={"query": [0.0, 0.0], "metric": "cosine"},
        ).status_code
        == 422
    )


def test_search_route_uses_service_di_without_get_db_and_keeps_repeatable_read(
    pg_search_session_factory: sessionmaker[Session],
    search_tenant_auth: tuple[TenantRecord, IssuedApiKey],
    isolated_app_factory,
    monkeypatch,
):
    tenant, _ = search_tenant_auth
    with pg_search_session_factory() as session:
        repo = VectorRepository(session, tenant_id=tenant.id)
        repo.create_collection("di_col", 2)
        repo.add_vector("di_col", Vector("v1", (1.0, 0.0), {"ok": True}))

    def fail_if_called(*_args, **_kwargs):
        raise AssertionError("Search execution must not use get_db or create engines")

    monkeypatch.setattr(session_module, "create_db_engine", fail_if_called)
    monkeypatch.setattr(session_module, "get_default_engine", fail_if_called)

    observed_isolation: list[str] = []
    closed_sessions: list[bool] = []

    class _TrackedSessionFactory:
        def __call__(self):
            real_session = pg_search_session_factory()
            orig_close = real_session.close

            def tracked_close() -> None:
                closed_sessions.append(True)
                orig_close()

            real_session.close = tracked_close  # type: ignore[method-assign]
            return real_session

    class _IsolationSpyRepo(VectorRepository):
        def get_collection(self, name: str):
            iso = self._session.execute(
                text("SHOW transaction_isolation")
            ).scalar_one()
            observed_isolation.append(iso)
            return super().get_collection(name)

    application = isolated_app_factory()
    application.dependency_overrides[get_db] = fail_if_called
    application.dependency_overrides[get_current_tenant] = lambda: (
        AuthenticatedTenant(
            tenant_id=tenant.id,
            tenant_name=tenant.name,
            api_key_id=uuid.uuid4(),
        )
    )
    application.dependency_overrides[get_vector_search_service] = lambda: (
        VectorSearchService(
            _TrackedSessionFactory(),
            repository_factory=lambda s, tid: _IsolationSpyRepo(
                s, tenant_id=tid, autocommit=False
            ),
        )
    )
    try:
        with TestClient(application) as test_client:
            resp = test_client.post(
                "/collections/di_col/search",
                json={"query": [1.0, 0.0], "k": 1, "metric": "cosine"},
            )
    finally:
        application.dependency_overrides.clear()

    assert resp.status_code == 200
    assert resp.json()["results"][0]["vector_id"] == "v1"
    assert observed_isolation == ["repeatable read"]
    assert closed_sessions == [True]


def test_get_vector_search_service_dependency_reuses_default_factory(
    monkeypatch,
):
    sentinel_factory = object()
    monkeypatch.setattr(
        deps_module, "get_default_session_factory", lambda: sentinel_factory
    )
    service = get_vector_search_service()
    assert isinstance(service, VectorSearchService)
    assert service._session_factory is sentinel_factory


def test_search_error_mappings_and_safe_500_without_leaks(isolated_app_factory):
    application = isolated_app_factory()

    class _ErrorService:
        def __init__(self, exc: Exception) -> None:
            self._exc = exc

        def search(self, **_kwargs):
            raise self._exc

    application.dependency_overrides[get_current_tenant] = lambda: (
        AuthenticatedTenant(
            tenant_id=uuid.uuid4(),
            tenant_name="err-test",
            api_key_id=uuid.uuid4(),
        )
    )
    try:
        application.dependency_overrides[get_vector_search_service] = lambda: (
            _ErrorService(UnsupportedMetricError("Unsupported metric: foo"))
        )
        with TestClient(application) as test_client:
            unsupported_resp = test_client.post(
                "/collections/docs/search",
                json={"query": [1.0, 2.0]},
            )
        assert unsupported_resp.status_code == 422

        secret_storage = StorageError("DB failed")
        secret_storage.__cause__ = OperationalError(
            "SELECT * FROM vectors",
            {},
            Exception(
                "postgresql+psycopg://admin:secret_pw@db.internal:5435/prod"
            ),
        )
        application.dependency_overrides[get_vector_search_service] = lambda: (
            _ErrorService(secret_storage)
        )
        with TestClient(application) as test_client:
            err_resp = test_client.post(
                "/collections/docs/search",
                json={"query": [1.0, 2.0]},
            )
        assert err_resp.status_code == 500
        assert err_resp.json() == {"detail": "Internal storage error"}
        assert "secret_pw" not in err_resp.text
        assert "postgresql+psycopg" not in err_resp.text
        assert "SELECT * FROM vectors" not in err_resp.text
    finally:
        application.dependency_overrides.clear()


def test_openapi_documents_search_endpoint_and_existing_routes_work(
    client: TestClient,
):
    openapi_resp = client.get("/openapi.json")
    docs_resp = client.get("/docs")

    assert openapi_resp.status_code == 200
    assert docs_resp.status_code == 200
    assert "Swagger UI" in docs_resp.text

    schema = openapi_resp.json()
    paths = schema["paths"]
    search_path = "/collections/{collection_name}/search"
    assert search_path in paths
    assert set(paths[search_path].keys()) == {"post"}

    post_op = paths[search_path]["post"]
    assert {"200", "404", "422", "500"}.issubset(post_op["responses"].keys())

    components = schema["components"]["schemas"]
    assert "VectorSearchRequest" in components
    assert "VectorSearchResponse" in components
    assert "SearchResultResponse" in components

    req_props = components["VectorSearchRequest"]["properties"]
    assert req_props["k"]["maximum"] == MAX_SEARCH_K
    assert req_props["batch_size"]["maximum"] == MAX_SEARCH_BATCH_SIZE
    assert set(req_props["metric"]["enum"]) == {
        "cosine",
        "euclidean",
        "manhattan",
    }

    # Health, collection, and vector endpoints remain intact.
    assert client.get("/health").status_code == 200
    assert client.get("/health/ready").status_code == 200
    _seed_collection(
        client,
        "smoke",
        2,
        [{"vector_id": "v1", "values": [1.0, 0.0]}],
    )
    assert client.get("/collections/smoke/vectors/v1").status_code == 200
    assert (
        client.post(
            "/collections/smoke/search",
            json={"query": [1.0, 0.0]},
        ).status_code
        == 200
    )
