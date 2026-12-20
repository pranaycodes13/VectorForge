import json
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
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
    get_vector_search_service,
)
from app.core.vector import Vector
from app.database.models import ApiKeyRecord, TenantRecord
from app.database.session import (
    create_db_engine,
    create_session_factory,
)
from app.security.api_keys import generate_api_key, parse_api_key
from app.security.models import AuthenticatedTenant
from app.services.search_service import VectorSearchService
from app.storage.repository import VectorRepository
from scripts.bootstrap_tenant import bootstrap_tenant, issue_api_key_for_tenant
from tests.isolation import get_validated_test_database_url

_BACKEND_DIR = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def pg_auth_engine() -> Iterator[Engine]:
    """Create a migrated PostgreSQL engine for API auth & tenant tests."""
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
def pg_auth_session_factory(pg_auth_engine: Engine) -> sessionmaker[Session]:
    """Session factory bound to the PostgreSQL test database."""
    return create_session_factory(pg_auth_engine)


@pytest.fixture(autouse=True)
def clean_auth_tables(pg_auth_engine: Engine) -> None:
    """Truncate PostgreSQL tables before each API auth test."""
    with pg_auth_engine.begin() as connection:
        connection.execute(
            text("TRUNCATE TABLE vectors, collections, api_keys, tenants CASCADE")
        )


@pytest.fixture
def auth_app(
    pg_auth_session_factory: sessionmaker[Session],
    isolated_app_factory,
) -> Iterator[FastAPI]:
    """FastAPI app wired to the isolated PostgreSQL test session factory."""
    application = isolated_app_factory()

    def _override_get_db() -> Iterator[Session]:
        session = pg_auth_session_factory()
        try:
            yield session
        finally:
            session.close()

    application.dependency_overrides[get_db] = _override_get_db
    application.dependency_overrides[get_auth_session_factory] = lambda: (
        pg_auth_session_factory
    )
    application.dependency_overrides[get_readiness_session_factory] = lambda: (
        pg_auth_session_factory
    )
    application.dependency_overrides[get_vector_search_service] = lambda: (
        VectorSearchService(pg_auth_session_factory)
    )
    try:
        yield application
    finally:
        application.dependency_overrides.clear()


@pytest.fixture
def client(auth_app: FastAPI) -> Iterator[TestClient]:
    """Unauthenticated TestClient bound to auth_app."""
    with TestClient(auth_app) as test_client:
        yield test_client


def _auth_header(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


@pytest.mark.parametrize(
    ("method", "path", "payload"),
    [
        ("post", "/collections", {"name": "c1", "dimension": 2}),
        ("get", "/collections", None),
        ("get", "/collections/c1", None),
        ("delete", "/collections/c1", None),
        ("post", "/collections/c1/vectors", {"vector_id": "v1", "values": [1.0, 2.0]}),
        (
            "post",
            "/collections/c1/vectors/batch",
            {"vectors": [{"vector_id": "v1", "values": [1.0, 2.0]}]},
        ),
        ("get", "/collections/c1/vectors/v1", None),
        ("delete", "/collections/c1/vectors/v1", None),
        ("post", "/collections/c1/search", {"query": [1.0, 2.0]}),
    ],
)
def test_all_protected_endpoints_reject_missing_and_invalid_credentials(
    client: TestClient,
    pg_auth_session_factory: sessionmaker[Session],
    method: str,
    path: str,
    payload: dict[str, object] | None,
):
    _, issued = bootstrap_tenant(
        f"t-{uuid.uuid4().hex[:8]}",
        "k1",
        session_factory=pg_auth_session_factory,
    )
    wrong_secret_key = f"vf_{issued.public_id}.wrong_secret_material_0000"
    unknown_key = generate_api_key().full_key

    bad_headers = [
        {},
        {"Authorization": ""},
        {"Authorization": "Basic dXNlcjpwYXNz"},
        {"Authorization": "Bearer "},
        {"Authorization": "Bearer not-a-valid-key"},
        {"Authorization": f"Bearer {wrong_secret_key}"},
        {"Authorization": f"Bearer {unknown_key}"},
    ]
    for headers in bad_headers:
        if payload is None:
            resp = getattr(client, method)(path, headers=headers)
        else:
            resp = getattr(client, method)(path, json=payload, headers=headers)
        assert resp.status_code == 401
        assert resp.headers.get("www-authenticate") == "Bearer"
        assert issued.secret not in resp.text
        assert issued.key_hash not in resp.text

    # Health endpoints remain intentionally public.
    assert client.get("/health").status_code == 200
    assert client.get("/health/ready").status_code == 200


def test_revoked_expired_and_disabled_tenant_responses(
    client: TestClient,
    pg_auth_session_factory: sessionmaker[Session],
):
    tenant, active_key = bootstrap_tenant(
        "workspace-sec", "primary", session_factory=pg_auth_session_factory
    )
    _, second_key = issue_api_key_for_tenant(
        "workspace-sec", "secondary", session_factory=pg_auth_session_factory
    )

    revoked_issued = generate_api_key()
    expired_issued = generate_api_key()
    with pg_auth_session_factory() as session:
        now = datetime.now(UTC)
        session.add_all(
            [
                ApiKeyRecord(
                    tenant_id=tenant.id,
                    public_id=revoked_issued.public_id,
                    key_hash=revoked_issued.key_hash,
                    name="revoked",
                    revoked_at=now - timedelta(seconds=5),
                ),
                ApiKeyRecord(
                    tenant_id=tenant.id,
                    public_id=expired_issued.public_id,
                    key_hash=expired_issued.key_hash,
                    name="expired",
                    expires_at=now - timedelta(seconds=5),
                ),
            ]
        )
        session.commit()

    assert (
        client.get("/collections", headers=_auth_header(revoked_issued.full_key)).status_code
        == 401
    )
    assert (
        client.get("/collections", headers=_auth_header(expired_issued.full_key)).status_code
        == 401
    )

    # Active primary and secondary keys share access to the same tenant workspace.
    assert (
        client.post(
            "/collections",
            json={"name": "shared-ws", "dimension": 2},
            headers=_auth_header(active_key.full_key),
        ).status_code
        == 201
    )
    list_resp = client.get("/collections", headers=_auth_header(second_key.full_key))
    assert list_resp.status_code == 200
    assert [item["name"] for item in list_resp.json()["items"]] == ["shared-ws"]

    # Disable the tenant -> all valid keys return 403 Forbidden.
    with pg_auth_session_factory() as session:
        row = session.get(TenantRecord, tenant.id)
        assert row is not None
        row.is_active = False
        session.commit()

    for key in (active_key.full_key, second_key.full_key):
        resp = client.get("/collections", headers=_auth_header(key))
        assert resp.status_code == 403
        assert resp.json() == {"detail": "Tenant account is disabled"}


def test_cross_tenant_isolation_and_spoofing_protection_across_api(
    client: TestClient,
    pg_auth_session_factory: sessionmaker[Session],
):
    tenant_a, key_a = bootstrap_tenant(
        "tenant-alpha", "k-a", session_factory=pg_auth_session_factory
    )
    tenant_b, key_b = bootstrap_tenant(
        "tenant-beta", "k-b", session_factory=pg_auth_session_factory
    )
    hdr_a = _auth_header(key_a.full_key)
    hdr_b = _auth_header(key_b.full_key)

    # Tenant A creates private and same-named collections and inserts vectors.
    assert (
        client.post(
            "/collections",
            json={"name": "private-a", "dimension": 2},
            headers=hdr_a,
        ).status_code
        == 201
    )
    assert (
        client.post(
            "/collections",
            json={"name": "shared", "dimension": 2},
            headers=hdr_a,
        ).status_code
        == 201
    )
    assert (
        client.post(
            "/collections/shared/vectors",
            json={
                "vector_id": "v1",
                "values": [1.0, 0.0],
                "metadata": {"owner": "alpha"},
            },
            headers=hdr_a,
        ).status_code
        == 201
    )
    assert (
        client.post(
            "/collections/private-a/vectors",
            json={"vector_id": "secret-vec", "values": [0.0, 1.0]},
            headers=hdr_a,
        ).status_code
        == 201
    )

    # Tenant B can independently create its own collection named "shared" (even dim 3).
    assert (
        client.post(
            "/collections",
            json={"name": "shared", "dimension": 3},
            headers=hdr_b,
        ).status_code
        == 201
    )
    assert (
        client.post(
            "/collections/shared/vectors",
            json={
                "vector_id": "v1",
                "values": [0.0, 1.0, 0.0],
                "metadata": {"owner": "beta"},
            },
            headers=hdr_b,
        ).status_code
        == 201
    )

    # Collection lists are strictly tenant-isolated.
    assert [
        c["name"]
        for c in client.get("/collections", headers=hdr_a).json()["items"]
    ] == ["private-a", "shared"]
    assert [
        c["name"]
        for c in client.get("/collections", headers=hdr_b).json()["items"]
    ] == ["shared"]

    # Tenant B attempting any operation on Tenant A's "private-a" receives 404.
    assert client.get("/collections/private-a", headers=hdr_b).status_code == 404
    assert client.delete("/collections/private-a", headers=hdr_b).status_code == 404
    assert (
        client.post(
            "/collections/private-a/vectors",
            json={"vector_id": "inject", "values": [1.0, 0.0]},
            headers=hdr_b,
        ).status_code
        == 404
    )
    assert (
        client.post(
            "/collections/private-a/vectors/batch",
            json={"vectors": [{"vector_id": "inject2", "values": [1.0, 0.0]}]},
            headers=hdr_b,
        ).status_code
        == 404
    )
    assert (
        client.get(
            "/collections/private-a/vectors/secret-vec", headers=hdr_b
        ).status_code
        == 404
    )
    assert (
        client.delete(
            "/collections/private-a/vectors/secret-vec", headers=hdr_b
        ).status_code
        == 404
    )
    assert (
        client.post(
            "/collections/private-a/search",
            json={"query": [0.0, 1.0]},
            headers=hdr_b,
        ).status_code
        == 404
    )

    # Spoofed query/body tenant_id never grants cross-tenant access or overrides auth.
    spoof_query = f"?tenant_id={tenant_a.id}"
    assert (
        client.get(f"/collections/private-a{spoof_query}", headers=hdr_b).status_code
        == 404
    )
    assert [
        c["name"]
        for c in client.get(f"/collections{spoof_query}", headers=hdr_b).json()[
            "items"
        ]
    ] == ["shared"]
    # Authenticated as Tenant A with Tenant B's ID in query still writes/reads Tenant A.
    spoof_b_query = f"?tenant_id={tenant_b.id}"
    assert (
        client.post(
            f"/collections{spoof_b_query}",
            json={"name": "owned-by-a", "dimension": 2},
            headers=hdr_a,
        ).status_code
        == 201
    )
    assert (
        client.get("/collections/owned-by-a", headers=hdr_b).status_code == 404
    )
    assert (
        client.get("/collections/owned-by-a", headers=hdr_a).status_code == 200
    )

    # Searches on same-named collections stay isolated per tenant.
    search_a = client.post(
        "/collections/shared/search",
        json={"query": [1.0, 0.0], "k": 5, "metric": "cosine"},
        headers=hdr_a,
    )
    search_b = client.post(
        "/collections/shared/search",
        json={"query": [0.0, 1.0, 0.0], "k": 5, "metric": "cosine"},
        headers=hdr_b,
    )
    assert search_a.status_code == 200
    assert search_b.status_code == 200
    assert search_a.json()["results"][0]["metadata"] == {"owner": "alpha"}
    assert search_b.json()["results"][0]["metadata"] == {"owner": "beta"}

    # Tenant B deleting "shared" leaves Tenant A's "shared" and vectors intact.
    assert client.delete("/collections/shared", headers=hdr_b).status_code == 204
    assert client.get("/collections/shared", headers=hdr_b).status_code == 404
    assert client.get("/collections/shared", headers=hdr_a).status_code == 200
    assert (
        client.get("/collections/shared/vectors/v1", headers=hdr_a).status_code
        == 200
    )


def test_openapi_documents_bearer_auth_and_security_responses(
    client: TestClient,
):
    schema = client.get("/openapi.json").json()
    security_schemes = schema["components"]["securitySchemes"]
    assert "HTTPBearer" in security_schemes
    assert security_schemes["HTTPBearer"]["scheme"] == "bearer"

    for path, method in (
        ("/collections", "post"),
        ("/collections", "get"),
        ("/collections/{collection_name}", "get"),
        ("/collections/{collection_name}", "delete"),
        ("/collections/{collection_name}/vectors", "post"),
        ("/collections/{collection_name}/vectors/batch", "post"),
        ("/collections/{collection_name}/vectors/{vector_id}", "get"),
        ("/collections/{collection_name}/vectors/{vector_id}", "delete"),
        ("/collections/{collection_name}/search", "post"),
    ):
        op = schema["paths"][path][method]
        assert {"401", "403"}.issubset(op["responses"].keys())
        assert "security" in op

    for public_path in ("/health", "/health/ready"):
        op = schema["paths"][public_path]["get"]
        assert "security" not in op


def test_key_rotation_revokes_old_key_while_replacement_stays_valid(
    client: TestClient,
    pg_auth_session_factory: sessionmaker[Session],
):
    _, old_key = bootstrap_tenant(
        "rotate-ws", "old-key", session_factory=pg_auth_session_factory
    )
    _, new_key = issue_api_key_for_tenant(
        "rotate-ws", "new-key", session_factory=pg_auth_session_factory
    )

    assert (
        client.post(
            "/collections",
            json={"name": "docs", "dimension": 2},
            headers=_auth_header(old_key.full_key),
        ).status_code
        == 201
    )
    assert (
        client.get(
            "/collections", headers=_auth_header(new_key.full_key)
        ).status_code
        == 200
    )

    # Revoke the old key; replacement key must continue working.
    with pg_auth_session_factory() as session:
        record = session.execute(
            text("SELECT id FROM api_keys WHERE public_id = :pid"),
            {"pid": old_key.public_id},
        ).one()
        key_obj = session.get(ApiKeyRecord, record[0])
        assert key_obj is not None
        key_obj.revoked_at = datetime.now(UTC)
        session.commit()

    revoked_resp = client.get(
        "/collections", headers=_auth_header(old_key.full_key)
    )
    assert revoked_resp.status_code == 401
    assert revoked_resp.headers.get("www-authenticate") == "Bearer"
    assert old_key.secret not in revoked_resp.text

    still_valid = client.get(
        "/collections", headers=_auth_header(new_key.full_key)
    )
    assert still_valid.status_code == 200
    assert [c["name"] for c in still_valid.json()["items"]] == ["docs"]


def test_cross_tenant_documents_parity_and_spoofed_body_header_protection(
    client: TestClient,
    pg_auth_session_factory: sessionmaker[Session],
):
    tenant_a, key_a = bootstrap_tenant(
        "audit-tenant-a", "ka", session_factory=pg_auth_session_factory
    )
    _tenant_b, key_b = bootstrap_tenant(
        "audit-tenant-b", "kb", session_factory=pg_auth_session_factory
    )
    hdr_a = _auth_header(key_a.full_key)
    hdr_b = _auth_header(key_b.full_key)

    # Both tenants independently create "documents" with identical vector IDs.
    assert (
        client.post(
            "/collections",
            json={"name": "documents", "dimension": 2},
            headers=hdr_a,
        ).status_code
        == 201
    )
    assert (
        client.post(
            "/collections",
            json={"name": "documents", "dimension": 2},
            headers=hdr_b,
        ).status_code
        == 201
    )
    # Same-tenant duplicate still returns 409.
    assert (
        client.post(
            "/collections",
            json={"name": "documents", "dimension": 2},
            headers=hdr_a,
        ).status_code
        == 409
    )

    assert (
        client.post(
            "/collections/documents/vectors",
            json={
                "vector_id": "shared-id",
                "values": [1.0, 0.0],
                "metadata": {"workspace": "A"},
            },
            headers=hdr_a,
        ).status_code
        == 201
    )
    assert (
        client.post(
            "/collections/documents/vectors",
            json={
                "vector_id": "shared-id",
                "values": [0.0, 1.0],
                "metadata": {"workspace": "B"},
            },
            headers=hdr_b,
        ).status_code
        == 201
    )

    # Tenant A private collection cannot be deleted/read by Tenant B and stays intact.
    assert (
        client.post(
            "/collections",
            json={"name": "only-a", "dimension": 2},
            headers=hdr_a,
        ).status_code
        == 201
    )
    assert (
        client.post(
            "/collections/only-a/vectors",
            json={"vector_id": "v-keep", "values": [1.0, 1.0]},
            headers=hdr_a,
        ).status_code
        == 201
    )
    assert client.delete("/collections/only-a", headers=hdr_b).status_code == 404
    assert (
        client.delete("/collections/only-a/vectors/v-keep", headers=hdr_b).status_code
        == 404
    )
    assert client.get("/collections/only-a", headers=hdr_a).status_code == 200
    assert (
        client.get("/collections/only-a/vectors/v-keep", headers=hdr_a).status_code
        == 200
    )

    # Tenant B sending Tenant A's tenant_id in body, X-Tenant-ID header, and query
    # still resolves strictly as Tenant B.
    spoof_hdr_b = {**hdr_b, "X-Tenant-ID": str(tenant_a.id)}
    create_spoof = client.post(
        f"/collections?tenant_id={tenant_a.id}",
        json={
            "name": "spoof-check",
            "dimension": 2,
            "tenant_id": str(tenant_a.id),
        },
        headers=spoof_hdr_b,
    )
    assert create_spoof.status_code == 201
    assert client.get("/collections/spoof-check", headers=hdr_a).status_code == 404
    assert client.get("/collections/spoof-check", headers=hdr_b).status_code == 200

    search_spoof = client.post(
        f"/collections/documents/search?tenant_id={tenant_a.id}",
        json={"query": [1.0, 0.0], "k": 5, "tenant_id": str(tenant_a.id)},
        headers=spoof_hdr_b,
    )
    assert search_spoof.status_code == 200
    assert search_spoof.json()["results"][0]["metadata"] == {"workspace": "B"}


def test_app_without_dependency_overrides_still_enforces_auth(
    pg_auth_session_factory: sessionmaker[Session],
    isolated_app_factory,
    monkeypatch,
):
    monkeypatch.setattr(
        session_module,
        "get_default_session_factory",
        lambda: pg_auth_session_factory,
    )
    fresh_app = isolated_app_factory()
    assert fresh_app.dependency_overrides == {}

    _, issued = bootstrap_tenant(
        "no-override-ws", "k1", session_factory=pg_auth_session_factory
    )
    with TestClient(fresh_app) as fresh_client:
        assert fresh_client.get("/collections").status_code == 401
        assert (
            fresh_client.post(
                "/collections", json={"name": "c1", "dimension": 2}
            ).status_code
            == 401
        )
        assert (
            fresh_client.post(
                "/collections/c1/search", json={"query": [1.0, 2.0]}
            ).status_code
            == 401
        )
        assert fresh_client.get("/health").status_code == 200
        assert (
            fresh_client.post(
                "/collections",
                json={"name": "c1", "dimension": 2},
                headers=_auth_header(issued.full_key),
            ).status_code
            == 201
        )


def test_api_key_leakage_protection_and_auth_storage_error_sanitization(
    pg_auth_session_factory: sessionmaker[Session],
    isolated_app_factory,
):
    tenant, issued = bootstrap_tenant(
        "leak-check-ws", "leak-key", session_factory=pg_auth_session_factory
    )
    parsed = parse_api_key(issued.full_key)
    auth_ctx = AuthenticatedTenant(
        tenant_id=tenant.id,
        tenant_name=tenant.name,
        api_key_id=uuid.uuid4(),
    )

    for text_repr in (repr(issued), repr(parsed), repr(auth_ctx)):
        assert issued.secret not in text_repr
        assert issued.full_key not in text_repr

    # Simulate DB outage during authentication -> generic 500, zero token/SQL leakage.
    failing_session = pg_auth_session_factory()

    def _fail_execute(*_args, **_kwargs):
        raise OperationalError(
            "SELECT * FROM api_keys",
            {},
            Exception(
                "postgresql+psycopg://vectorforge:supersecret@localhost:5435/db"
            ),
        )

    failing_session.execute = _fail_execute  # type: ignore[method-assign]
    application = isolated_app_factory()

    application.dependency_overrides[get_auth_session_factory] = lambda: (
        lambda: failing_session
    )
    try:
        with TestClient(application) as test_client:
            openapi_text = json.dumps(test_client.get("/openapi.json").json())
            assert "vf_" not in openapi_text
            assert "key_hash" not in openapi_text

            resp = test_client.get(
                "/collections", headers=_auth_header(issued.full_key)
            )
    finally:
        application.dependency_overrides.clear()

    assert resp.status_code == 500
    assert resp.json() == {"detail": "Internal storage error"}
    assert issued.full_key not in resp.text
    assert issued.secret not in resp.text
    assert issued.key_hash not in resp.text
    assert "supersecret" not in resp.text
    assert "postgresql+psycopg" not in resp.text


def test_search_auth_session_separation_order_and_repeatable_read(
    pg_auth_engine: Engine,
    pg_auth_session_factory: sessionmaker[Session],
    isolated_app_factory,
):
    tenant, issued = bootstrap_tenant(
        "search-audit-ws", "search-key", session_factory=pg_auth_session_factory
    )
    with pg_auth_session_factory() as session:
        repo = VectorRepository(session, tenant_id=tenant.id)
        repo.create_collection("docs", 2)
        repo.add_vectors(
            "docs",
            [
                Vector("v1", (1.0, 0.0), {"tag": "match"}),
                Vector("v2", (0.0, 1.0), {"tag": "other"}),
            ],
        )

    phase_events: list[str] = []
    search_isolation: list[str] = []
    search_txids: list[int] = []
    executed_sql: list[str] = []
    auth_sessions: list[Session] = []
    search_sessions: list[Session] = []

    class _SearchSpyRepo(VectorRepository):
        def get_collection(self, name: str):
            phase_events.append("search_get_collection")
            search_isolation.append(
                self._session.execute(
                    text("SHOW transaction_isolation")
                ).scalar_one()
            )
            search_txids.append(
                int(self._session.execute(text("SELECT txid_current()")).scalar_one())
            )
            return super().get_collection(name)

        def search_vectors(
            self,
            collection_name: str,
            query,
            *,
            k: int = 5,
            metric: str = "cosine",
            collection=None,
        ):
            phase_events.append("search_pgvector")
            search_txids.append(
                int(self._session.execute(text("SELECT txid_current()")).scalar_one())
            )
            return super().search_vectors(
                collection_name,
                query,
                k=k,
                metric=metric,
                collection=collection,
            )

    application = isolated_app_factory()

    def _tracked_auth_session_factory() -> Session:
        sess = pg_auth_session_factory()
        auth_sessions.append(sess)
        phase_events.append("auth_session_open")
        orig_close = sess.close

        def tracked_close() -> None:
            phase_events.append("auth_session_close")
            orig_close()

        sess.close = tracked_close  # type: ignore[method-assign]
        return sess

    def _tracked_search_session() -> Session:
        sess = pg_auth_session_factory()
        search_sessions.append(sess)
        phase_events.append("search_session_open")
        orig_close = sess.close

        def tracked_close() -> None:
            phase_events.append("search_session_close")
            orig_close()

        sess.close = tracked_close  # type: ignore[method-assign]
        return sess

    application.dependency_overrides[get_auth_session_factory] = lambda: (
        _tracked_auth_session_factory
    )
    application.dependency_overrides[get_vector_search_service] = lambda: (
        VectorSearchService(
            _tracked_search_session,
            repository_factory=lambda s, tid: _SearchSpyRepo(
                s, tenant_id=tid, autocommit=False
            ),
        )
    )

    def _capture_sql(
        _conn, _cursor, statement, _parameters, _context, _executemany
    ):
        executed_sql.append(statement)

    event.listen(pg_auth_engine, "before_cursor_execute", _capture_sql)
    try:
        with TestClient(application) as test_client:
            resp = test_client.post(
                "/collections/docs/search",
                json={"query": [1.0, 0.0], "k": 1, "metric": "cosine"},
                headers=_auth_header(issued.full_key),
            )
    finally:
        event.remove(pg_auth_engine, "before_cursor_execute", _capture_sql)
        application.dependency_overrides.clear()

    assert resp.status_code == 200
    assert resp.json()["results"][0]["vector_id"] == "v1"
    assert len(auth_sessions) == 1
    assert len(search_sessions) == 1
    assert auth_sessions[0] is not search_sessions[0]
    assert phase_events == [
        "auth_session_open",
        "auth_session_close",
        "search_session_open",
        "search_get_collection",
        "search_pgvector",
        "search_session_close",
    ]
    assert search_isolation == ["repeatable read"]
    assert len(search_txids) == 2
    assert len(set(search_txids)) == 1
    assert not any(
        sql.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE"))
        for sql in executed_sql
    )
