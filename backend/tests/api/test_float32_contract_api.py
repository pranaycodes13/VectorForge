import uuid
from collections.abc import Iterator
from pathlib import Path

import numpy as np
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
    get_readiness_session_factory,
    get_vector_search_service,
)
from app.core.numeric_contract import max_safe_float32_component
from app.database.models import TenantRecord
from app.database.session import create_db_engine, create_session_factory
from app.security.api_keys import IssuedApiKey
from app.services.search_service import VectorSearchService
from scripts.bootstrap_tenant import bootstrap_tenant
from tests.isolation import get_validated_test_database_url

_BACKEND_DIR = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def pg_contract_engine() -> Iterator[Engine]:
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
def pg_contract_sf(pg_contract_engine: Engine) -> sessionmaker[Session]:
    return create_session_factory(pg_contract_engine)


@pytest.fixture(autouse=True)
def clean_contract_tables(pg_contract_engine: Engine) -> None:
    with pg_contract_engine.begin() as conn:
        conn.execute(
            text("TRUNCATE TABLE vectors, collections, api_keys, tenants CASCADE")
        )


@pytest.fixture
def contract_auth(
    pg_contract_sf: sessionmaker[Session],
) -> tuple[TenantRecord, IssuedApiKey]:
    return bootstrap_tenant(
        f"contract-{uuid.uuid4().hex[:8]}",
        "contract-key",
        session_factory=pg_contract_sf,
    )


@pytest.fixture
def contract_client(
    pg_contract_sf: sessionmaker[Session],
    contract_auth: tuple[TenantRecord, IssuedApiKey],
    isolated_app_factory,
) -> Iterator[TestClient]:
    _, issued = contract_auth
    application: FastAPI = isolated_app_factory()

    def _override_get_db() -> Iterator[Session]:
        session = pg_contract_sf()
        try:
            yield session
        finally:
            session.close()

    application.dependency_overrides[get_db] = _override_get_db
    application.dependency_overrides[get_auth_session_factory] = lambda: (
        pg_contract_sf
    )
    application.dependency_overrides[get_readiness_session_factory] = lambda: (
        pg_contract_sf
    )
    application.dependency_overrides[get_vector_search_service] = lambda: (
        VectorSearchService(pg_contract_sf)
    )

    with TestClient(
        application,
        headers={"Authorization": f"Bearer {issued.full_key}"},
    ) as client:
        yield client
    application.dependency_overrides.clear()


def test_float32_api_contract_enforcement_and_zero_vector_semantics(
    contract_client: TestClient,
):
    too_wide = contract_client.post(
        "/collections", json={"name": "too_wide", "dimension": 16001}
    )
    assert too_wide.status_code == 422

    ok_col = contract_client.post(
        "/collections", json={"name": "c3", "dimension": 3}
    )
    assert ok_col.status_code == 201

    # Persisted float32 round-trip on POST and GET
    raw = [0.1, 0.2, 0.3]
    expected_f32 = [float(np.float32(x)) for x in raw]
    ins = contract_client.post(
        "/collections/c3/vectors",
        json={"vector_id": "v_round", "values": raw, "metadata": {"k": "v"}},
    )
    assert ins.status_code == 201
    assert ins.json()["values"] == expected_f32
    got = contract_client.get("/collections/c3/vectors/v_round")
    assert got.status_code == 200
    assert got.json()["values"] == expected_f32

    # Invalid float32 inputs return 422
    m_3 = max_safe_float32_component(3)
    over_m_3 = float(np.nextafter(np.float32(m_3), np.float32(np.inf)))
    invalid_vectors = [
        [1.0, 1e-50, 0.0],
        [1.0, 1e-200, 0.0],
        [1e39, 0.0, 0.0],
        [over_m_3, 0.0, 0.0],
        [1e-25, 0.0, 0.0],
    ]
    for idx, bad_vals in enumerate(invalid_vectors):
        resp = contract_client.post(
            "/collections/c3/vectors",
            json={"vector_id": f"bad_{idx}", "values": bad_vals},
        )
        assert resp.status_code == 422

    # Zero vector insertion succeeds; L2/L1 search succeeds, cosine returns 422
    z_ins = contract_client.post(
        "/collections/c3/vectors",
        json={"vector_id": "v_zero", "values": [0.0, 0.0, 0.0]},
    )
    assert z_ins.status_code == 201

    l2 = contract_client.post(
        "/collections/c3/search",
        json={"query": [0.0, 0.0, 0.0], "k": 2, "metric": "euclidean"},
    )
    assert l2.status_code == 200
    assert l2.json()["results"][0]["vector_id"] == "v_zero"

    l1 = contract_client.post(
        "/collections/c3/search",
        json={"query": [0.0, 0.0, 0.0], "k": 2, "metric": "manhattan"},
    )
    assert l1.status_code == 200
    assert l1.json()["results"][0]["vector_id"] == "v_zero"

    cos_zero_candidate = contract_client.post(
        "/collections/c3/search",
        json={"query": [1.0, 0.0, 0.0], "k": 2, "metric": "cosine"},
    )
    assert cos_zero_candidate.status_code == 422
    assert "zero vectors" in cos_zero_candidate.json()["detail"].lower()

    # Search rejects contract violations with 422
    for bad_q in invalid_vectors:
        bad_search = contract_client.post(
            "/collections/c3/search",
            json={"query": bad_q, "k": 2, "metric": "euclidean"},
        )
        assert bad_search.status_code == 422
