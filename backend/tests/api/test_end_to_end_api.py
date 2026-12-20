import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic.config import Config
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text
from sqlalchemy.orm import Session, sessionmaker

from alembic import command
from app.api.dependencies import (
    get_auth_session_factory,
    get_current_tenant,
    get_db,
    get_readiness_session_factory,
    get_vector_search_service,
)
from app.api.schemas.search import MAX_SEARCH_BATCH_SIZE, MAX_SEARCH_K
from app.api.schemas.vectors import MAX_VECTOR_BATCH_SIZE
from app.core.exceptions import DuplicateCollectionError, DuplicateVectorError
from app.core.vector import Vector
from app.database.models import TenantRecord
from app.database.session import (
    create_db_engine,
    create_session_factory,
)
from app.indexing import BruteForceIndex
from app.security.api_keys import IssuedApiKey
from app.security.models import AuthenticatedTenant
from app.services.collection_service import CollectionService
from app.services.search_service import VectorSearchService
from app.services.vector_service import VectorService
from scripts.bootstrap_tenant import bootstrap_tenant
from tests.isolation import get_validated_test_database_url

_BACKEND_DIR = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def pg_e2e_engine() -> Iterator[Engine]:
    """Create a migrated PostgreSQL engine for end-to-end API tests."""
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
def pg_e2e_session_factory(
    pg_e2e_engine: Engine,
) -> sessionmaker[Session]:
    """Provide a session factory bound to the PostgreSQL test database."""
    return create_session_factory(pg_e2e_engine)


@pytest.fixture(autouse=True)
def clean_e2e_tables(pg_e2e_engine: Engine) -> None:
    """Reset PostgreSQL tables between end-to-end API tests."""
    with pg_e2e_engine.begin() as connection:
        connection.execute(
            text("TRUNCATE TABLE vectors, collections, api_keys, tenants CASCADE")
        )


@pytest.fixture
def e2e_tenant_auth(
    pg_e2e_session_factory: sessionmaker[Session],
) -> tuple[TenantRecord, IssuedApiKey]:
    """Create a real tenant + Bearer API key for end-to-end API tests."""
    return bootstrap_tenant(
        f"e2e-api-{uuid.uuid4().hex[:8]}",
        "e2e-test-key",
        session_factory=pg_e2e_session_factory,
    )


@pytest.fixture
def e2e_app(
    pg_e2e_session_factory: sessionmaker[Session],
    isolated_app_factory,
) -> Iterator[FastAPI]:
    """FastAPI app wired to the isolated PostgreSQL test database."""
    application = isolated_app_factory()

    def _override_get_db() -> Iterator[Session]:
        session = pg_e2e_session_factory()
        try:
            yield session
        finally:
            session.close()

    application.dependency_overrides[get_db] = _override_get_db
    application.dependency_overrides[get_auth_session_factory] = lambda: (
        pg_e2e_session_factory
    )
    application.dependency_overrides[get_readiness_session_factory] = lambda: (
        pg_e2e_session_factory
    )
    application.dependency_overrides[get_vector_search_service] = lambda: (
        VectorSearchService(pg_e2e_session_factory)
    )
    try:
        yield application
    finally:
        application.dependency_overrides.clear()


@pytest.fixture
def client(
    e2e_app: FastAPI,
    e2e_tenant_auth: tuple[TenantRecord, IssuedApiKey],
) -> Iterator[TestClient]:
    """TestClient bound to e2e_app with Bearer auth."""
    _, issued = e2e_tenant_auth
    with TestClient(e2e_app) as test_client:
        test_client.headers.update(
            {"Authorization": f"Bearer {issued.full_key}"}
        )
        yield test_client


def test_full_api_lifecycle_end_to_end(
    client: TestClient,
    pg_e2e_engine: Engine,
):
    collection_name = "e2e_audit_collection"

    # 1. Create collection
    create_col = client.post(
        "/collections",
        json={"name": collection_name, "dimension": 3},
    )
    assert create_col.status_code == 201
    assert create_col.json()["name"] == collection_name
    assert create_col.json()["dimension"] == 3

    # 2. Insert a single vector
    v1_payload = {
        "vector_id": "v1",
        "values": [1.0, 0.0, 0.0],
        "metadata": {"source": "single", "rank_hint": 1},
    }
    single_resp = client.post(
        f"/collections/{collection_name}/vectors",
        json=v1_payload,
    )
    assert single_resp.status_code == 201
    assert single_resp.json() == v1_payload

    # 3. Bulk insert multiple vectors
    batch_items = [
        {
            "vector_id": "v2",
            "values": [0.9, 0.1, 0.0],
            "metadata": {"source": "batch", "page": 2},
        },
        {
            "vector_id": "v3",
            "values": [0.0, 1.0, 0.0],
            "metadata": {"source": "batch", "page": 3},
        },
        {
            "vector_id": "v4",
            "values": [0.0, 0.0, 1.0],
            "metadata": {"source": "batch", "page": 4},
        },
        {
            "vector_id": "v5",
            "values": [-1.0, 0.0, 0.0],
            "metadata": {"source": "batch", "page": 5},
        },
    ]
    batch_resp = client.post(
        f"/collections/{collection_name}/vectors/batch",
        json={"vectors": batch_items},
    )
    assert batch_resp.status_code == 201
    assert batch_resp.json()["inserted_count"] == 4

    # 4. Retrieve single vector and verify metadata
    get_v1 = client.get(f"/collections/{collection_name}/vectors/v1")
    assert get_v1.status_code == 200
    assert get_v1.json() == v1_payload

    # 5-7. Search across all metrics, compare with BruteForceIndex, check metadata
    import numpy as np

    all_raw = [v1_payload, *batch_items]
    oracle = BruteForceIndex()
    oracle.add_many(
        [
            Vector(
                str(item["vector_id"]),
                tuple(float(np.float32(v)) for v in item["values"]),  # type: ignore[attr-defined]
                dict(item["metadata"]),  # type: ignore[arg-type]
            )
            for item in all_raw
        ]
    )

    query = [1.0, 0.2, 0.0]
    f32_query = [float(np.float32(v)) for v in query]
    for metric in ("cosine", "euclidean", "manhattan"):
        search_resp = client.post(
            f"/collections/{collection_name}/search",
            json={"query": query, "k": 4, "metric": metric, "batch_size": 2},
        )
        assert search_resp.status_code == 200
        body = search_resp.json()
        expected = oracle.search(f32_query, k=4, metric=metric)

        assert body["returned_count"] == len(expected) == 4
        assert [r["vector_id"] for r in body["results"]] == [
            r.vector_id for r in expected
        ]
        for got, exp in zip(body["results"], expected):
            assert got["distance"] == pytest.approx(exp.distance, abs=1e-6)
            assert got["metadata"] == dict(exp.metadata)

    # 8. Delete one vector (v1)
    del_v1 = client.delete(f"/collections/{collection_name}/vectors/v1")
    assert del_v1.status_code == 204
    assert del_v1.content == b""

    # 9. Search again and verify deletion is reflected
    assert (
        client.get(f"/collections/{collection_name}/vectors/v1").status_code
        == 404
    )
    oracle.remove("v1")
    after_del_search = client.post(
        f"/collections/{collection_name}/search",
        json={"query": query, "k": 5, "metric": "cosine"},
    )
    assert after_del_search.status_code == 200
    after_body = after_del_search.json()
    expected_after = oracle.search(query, k=5, metric="cosine")
    assert after_body["returned_count"] == 4
    assert [r["vector_id"] for r in after_body["results"]] == [
        r.vector_id for r in expected_after
    ]
    assert "v1" not in [r["vector_id"] for r in after_body["results"]]

    # 10. Delete collection
    del_col = client.delete(f"/collections/{collection_name}")
    assert del_col.status_code == 204
    assert del_col.content == b""

    # 11. Verify both collection and cascade-deleted vectors are gone in DB
    with pg_e2e_engine.connect() as connection:
        col_count = connection.execute(
            text("SELECT COUNT(*) FROM collections")
        ).scalar_one()
        vec_count = connection.execute(
            text("SELECT COUNT(*) FROM vectors")
        ).scalar_one()
        assert col_count == 0
        assert vec_count == 0

    # 12. Verify all collection-scoped endpoints now return 404
    assert client.get(f"/collections/{collection_name}").status_code == 404
    assert (
        client.get(f"/collections/{collection_name}/vectors/v2").status_code
        == 404
    )
    assert (
        client.post(
            f"/collections/{collection_name}/vectors",
            json={"vector_id": "v6", "values": [1.0, 0.0, 0.0]},
        ).status_code
        == 404
    )
    assert (
        client.post(
            f"/collections/{collection_name}/vectors/batch",
            json={
                "vectors": [
                    {"vector_id": "v6", "values": [1.0, 0.0, 0.0]}
                ]
            },
        ).status_code
        == 404
    )
    assert (
        client.delete(f"/collections/{collection_name}/vectors/v2").status_code
        == 404
    )
    assert (
        client.post(
            f"/collections/{collection_name}/search",
            json={"query": query},
        ).status_code
        == 404
    )
    assert client.delete(f"/collections/{collection_name}").status_code == 404


def test_cross_endpoint_unexpected_error_and_whitespace_validation(
    isolated_app_factory,
):
    application = isolated_app_factory()
    application.dependency_overrides[get_current_tenant] = lambda: (
        AuthenticatedTenant(
            tenant_id=uuid.uuid4(),
            tenant_name="whitespace-test",
            api_key_id=uuid.uuid4(),
        )
    )

    @application.get("/_test_unexpected")
    def _boom():
        raise RuntimeError(
            "postgresql+psycopg://admin:secret_pw@db.internal:5435/prod"
        )

    with TestClient(application, raise_server_exceptions=False) as test_client:
        err_resp = test_client.get("/_test_unexpected")
        assert err_resp.status_code == 500
        assert err_resp.json() == {"detail": "Internal server error"}
        assert "secret_pw" not in err_resp.text
        assert "postgresql+psycopg" not in err_resp.text
        assert "RuntimeError" not in err_resp.text

        # Whitespace-only collection names / vector IDs consistently return 422.
        assert (
            test_client.post(
                "/collections/%20%20/vectors",
                json={"vector_id": "v1", "values": [1.0, 2.0]},
            ).status_code
            == 422
        )
        assert (
            test_client.get("/collections/docs/vectors/%20%20").status_code
            == 422
        )
        assert (
            test_client.delete("/collections/docs/vectors/%20%20").status_code
            == 422
        )
        assert (
            test_client.post(
                "/collections/%20%20/search",
                json={"query": [1.0, 2.0]},
            ).status_code
            == 422
        )


def test_session_remains_usable_after_failed_write_rollback(
    pg_e2e_session_factory: sessionmaker[Session],
    e2e_tenant_auth: tuple[TenantRecord, IssuedApiKey],
):
    tenant, _ = e2e_tenant_auth
    with pg_e2e_session_factory() as session:
        col_svc = CollectionService(session, tenant_id=tenant.id)
        vec_svc = VectorService(session, tenant_id=tenant.id)

        col_svc.create_collection("recovery", 2)
        with pytest.raises(DuplicateCollectionError):
            col_svc.create_collection("recovery", 2)

        # Session must still be usable after rollback in CollectionService.
        vec_svc.add_vector("recovery", Vector("v1", (1.0, 2.0)))
        with pytest.raises(DuplicateVectorError):
            vec_svc.add_vector("recovery", Vector("v1", (3.0, 4.0)))

        # Session must still be usable after rollback in VectorService.
        vec_svc.add_vector("recovery", Vector("v2", (5.0, 6.0)))
        assert vec_svc.get_vector("recovery", "v2").values == (5.0, 6.0)


def test_complete_openapi_contract_and_docs(client: TestClient):
    openapi_resp = client.get("/openapi.json")
    docs_resp = client.get("/docs")

    assert openapi_resp.status_code == 200
    assert docs_resp.status_code == 200
    assert "Swagger UI" in docs_resp.text

    schema = openapi_resp.json()
    paths = schema["paths"]
    expected_paths = {
        "/health": {"get"},
        "/health/ready": {"get"},
        "/collections": {"get", "post"},
        "/collections/{collection_name}": {"get", "delete"},
        "/collections/{collection_name}/vectors": {"post"},
        "/collections/{collection_name}/vectors/batch": {"post"},
        "/collections/{collection_name}/vectors/{vector_id}": {"get", "delete"},
        "/collections/{collection_name}/search": {"post"},
    }
    assert set(paths.keys()) == set(expected_paths.keys())
    for path, methods in expected_paths.items():
        assert set(paths[path].keys()) == methods

    schemas = schema["components"]["schemas"]
    for model_name in (
        "CollectionCreateRequest",
        "CollectionResponse",
        "CollectionListResponse",
        "VectorCreateRequest",
        "VectorBatchCreateRequest",
        "VectorResponse",
        "VectorBatchCreateResponse",
        "VectorSearchRequest",
        "VectorSearchResponse",
        "SearchResultResponse",
    ):
        assert model_name in schemas

    assert (
        schemas["VectorBatchCreateRequest"]["properties"]["vectors"]["maxItems"]
        == MAX_VECTOR_BATCH_SIZE
    )
    search_props = schemas["VectorSearchRequest"]["properties"]
    assert search_props["k"]["maximum"] == MAX_SEARCH_K
    assert search_props["batch_size"]["maximum"] == MAX_SEARCH_BATCH_SIZE
    assert set(search_props["metric"]["enum"]) == {
        "cosine",
        "euclidean",
        "manhattan",
    }
