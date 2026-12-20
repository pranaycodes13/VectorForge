"""Step 15.6.18 isolated experiment tests: pgvector Euclidean, Manhattan & Cosine parity."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import numpy as np
import pytest
from dotenv import dotenv_values
from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import URL

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SCRIPTS_DIR = _REPO_ROOT / "scripts"
_BACKEND_DIR = _REPO_ROOT / "backend"
for p in (str(_SCRIPTS_DIR), str(_BACKEND_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from app.core.exceptions import VectorValidationError  # noqa: E402
from app.database.models import TenantRecord  # noqa: E402
from app.database.session import create_db_engine, create_session_factory  # noqa: E402
from app.services.search_service import VectorSearchService  # noqa: E402
from benchmark_pgvector_metric_parity import (  # noqa: E402
    BENCHMARK_TENANT_NAME,
    DATASETS,
    compare_pair,
    format_pgvector_literal,
    generate_queries,
    load_source_vectors_readonly,
    oracle_metric_topk,
    pgvector_metric_search,
)

ENV_FILE = _REPO_ROOT / ".env.local-benchmark"
SECRET_DIR = Path(os.getenv("VECTORFORGE_EXPERIMENT_SECRET_DIR") or (Path.home() / "VectorForgeBackups" / "pgvector-experiment"))


@pytest.fixture(scope="module")
def experiment_clients():
    if not ENV_FILE.is_file() or not (SECRET_DIR / "runtime_password.txt").is_file():
        pytest.skip("Benchmark environment files not present")
    env = {k: v for k, v in dotenv_values(ENV_FILE).items() if v is not None}
    app_pw = (SECRET_DIR / "runtime_password.txt").read_text(encoding="ascii").strip()

    vf_engine = create_db_engine(
        env["DATABASE_URL"], pool_size=2, max_overflow=0, pool_timeout=5.0
    )
    vf_sf = create_session_factory(vf_engine)
    vf_service = VectorSearchService(vf_sf)
    pgv_engine = create_engine(
        URL.create(
            drivername="postgresql+psycopg",
            username="vectorforge_pgvector_app",
            password=app_pw,
            host="127.0.0.1",
            port=5436,
            database="vectorforge_pgvector_experiment",
        ),
        pool_size=2,
        max_overflow=0,
        pool_timeout=5.0,
    )
    with vf_sf() as s:
        tenant_id = s.execute(
            select(TenantRecord.id).where(TenantRecord.name == BENCHMARK_TENANT_NAME)
        ).scalar_one()
    try:
        yield vf_engine, pgv_engine, vf_service, tenant_id
    finally:
        pgv_engine.dispose()
        vf_engine.dispose()


@pytest.mark.parametrize("metric", ["euclidean", "manhattan", "cosine"])
def test_tie_fixture_parity_all_metrics(experiment_clients, metric: str) -> None:
    vf_engine, pgv_engine, vf_service, tenant_id = experiment_clients
    ids_tie, mat_tie = load_source_vectors_readonly(
        vf_engine, tenant_id, "bench_tie_fixture", 16
    )
    q = np.ones(16, dtype=np.float64)
    q_lit = format_pgvector_literal(q.astype(np.float32))

    ref_a, _ = oracle_metric_topk(ids_tie, mat_tie, q, metric, 8, quantize_float32=False)
    ref_b, _ = oracle_metric_topk(ids_tie, mat_tie, q, metric, 8, quantize_float32=True)
    ref_c = pgvector_metric_search(pgv_engine, "bench_tie_fixture", 16, metric, q_lit, 8)
    vf_res = vf_service.search("bench_tie_fixture", q.tolist(), k=8, metric=metric, tenant_id=tenant_id)

    assert [x[0] for x in ref_c] == [x[0] for x in ref_a]
    assert [x[0] for x in ref_c] == [x[0] for x in ref_b]
    assert [r.vector_id for r in vf_res] == [x[0] for x in ref_a]


@pytest.mark.parametrize("metric", ["euclidean", "manhattan"])
def test_zero_query_allowed_for_l2_and_l1(experiment_clients, metric: str) -> None:
    _, pgv_engine, vf_service, tenant_id = experiment_clients
    q_zero = np.zeros(16, dtype=np.float64)
    q_lit = format_pgvector_literal(q_zero.astype(np.float32))

    vf_res = vf_service.search(
        "bench_tie_fixture", q_zero.tolist(), k=8, metric=metric, tenant_id=tenant_id
    )
    pgv_res = pgvector_metric_search(pgv_engine, "bench_tie_fixture", 16, metric, q_lit, 8)

    assert [r.vector_id for r in vf_res] == [x[0] for x in pgv_res]
    assert all(np.isfinite(x[1]) for x in pgv_res)


def test_zero_query_cosine_divergence(experiment_clients) -> None:
    _, pgv_engine, vf_service, tenant_id = experiment_clients
    q_zero = np.zeros(16, dtype=np.float64)
    q_lit = format_pgvector_literal(q_zero.astype(np.float32))

    with pytest.raises(VectorValidationError, match="zero vectors"):
        vf_service.search(
            "bench_tie_fixture", q_zero.tolist(), k=8, metric="cosine", tenant_id=tenant_id
        )

    pgv_res = pgvector_metric_search(pgv_engine, "bench_tie_fixture", 16, "cosine", q_lit, 8)
    assert len(pgv_res) == 8
    assert all(np.isnan(d) for _, d in pgv_res)


@pytest.mark.parametrize("metric", ["euclidean", "manhattan", "cosine"])
@pytest.mark.parametrize(
    "scenario_id,k",
    [("A1", 10), ("A3", 50), ("B2", 10), ("B3", 50)],
)
def test_representative_dataset_exact_parity(
    experiment_clients, metric: str, scenario_id: str, k: int
) -> None:
    vf_engine, pgv_engine, _, tenant_id = experiment_clients
    spec = next(s for s in DATASETS if s.scenario_id == scenario_id)
    ids, matrix64 = load_source_vectors_readonly(
        vf_engine, tenant_id, spec.collection_name, spec.dimension
    )
    queries = generate_queries(10, spec.dimension, spec.seed_offset)

    tol = {"cosine": 1e-6, "euclidean": 1e-5, "manhattan": 5e-4}[metric]
    for q in queries:
        q_lit = format_pgvector_literal(q.astype(np.float32))
        ref_a, _ = oracle_metric_topk(ids, matrix64, q, metric, k, quantize_float32=False)
        ref_b, _ = oracle_metric_topk(ids, matrix64, q, metric, k, quantize_float32=True)
        ref_c = pgvector_metric_search(
            pgv_engine, spec.collection_name, spec.dimension, metric, q_lit, k
        )

        cmp_ca = compare_pair(ref_c, ref_a)
        cmp_cb = compare_pair(ref_c, ref_b)
        assert cmp_ca["recall"] == 1.0
        assert cmp_ca["exact_order"] is True
        assert cmp_cb["exact_order"] is True
        assert cmp_ca["rank_inversions"] == 0
        assert cmp_ca["non_finite_count"] == 0
        assert cmp_ca["max_abs_diff"] < tol


def test_destination_remains_without_ann_indexes(experiment_clients) -> None:
    _, pgv_engine, _, _ = experiment_clients
    with pgv_engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT indexname, indexdef FROM pg_indexes "
                "WHERE schemaname = 'pgvector_experiment' ORDER BY indexname"
            )
        ).all()
    assert len(rows) == 4
    assert all("btree" in idxdef and "hnsw" not in idxdef and "ivfflat" not in idxdef for _, idxdef in rows)
