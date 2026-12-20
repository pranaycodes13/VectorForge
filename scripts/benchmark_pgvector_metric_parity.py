"""Step 15.6.18 (Steps B, C, D, E, F, I): Exact parity across Euclidean, Manhattan & Cosine.

Reads authoritative float64 vectors from vectorforge_benchmark (BEGIN READ ONLY),
computes full-collection Reference A (float64) and Reference B (float32-quantized
with float64 accumulation), queries pgvector_experiment via SELECT-only role
vectorforge_pgvector_app (Reference C), and compares all metrics separately.
"""

from __future__ import annotations

import argparse
import csv
import gc
import json
import statistics
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
import os
from pathlib import Path
from typing import Any

import numpy as np
from dotenv import dotenv_values
from sqlalchemy import Engine, create_engine, select, text
from sqlalchemy.engine import URL

_REPO_ROOT = Path(__file__).resolve().parents[1]
_BACKEND_DIR = _REPO_ROOT / "backend"
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from app.core.distance import prepare_cosine_query  # noqa: E402
from app.database.models import CollectionRecord, TenantRecord, VectorRecord  # noqa: E402
from app.database.session import create_db_engine, create_session_factory  # noqa: E402
from app.services.search_service import VectorSearchService  # noqa: E402

FIXED_SEED = 20261215
BENCHMARK_TENANT_NAME = "vfbench_tenant_20261215"
DEFAULT_ENV_FILE = _REPO_ROOT / ".env.local-benchmark"
DEFAULT_SECRET_DIR = Path(os.getenv("VECTORFORGE_EXPERIMENT_SECRET_DIR") or (Path.home() / "VectorForgeBackups" / "pgvector-experiment"))
DEFAULT_OUT_DIR = _REPO_ROOT / "benchmarks" / "results" / "metric_precision_2026-12-17"

ALLOWED_PGV_TABLES: dict[int, str] = {
    16: "pgvector_experiment.vectors_16",
    128: "pgvector_experiment.vectors_128",
    384: "pgvector_experiment.vectors_384",
    768: "pgvector_experiment.vectors_768",
}

METRIC_OPERATORS: dict[str, str] = {
    "cosine": "<=>",
    "euclidean": "<->",
    "manhattan": "<+>",
}


@dataclass(frozen=True)
class DatasetSpec:
    scenario_id: str
    collection_name: str
    vector_count: int
    dimension: int
    seed_offset: int


DATASETS: tuple[DatasetSpec, ...] = (
    DatasetSpec("A1", "bench_a1_1k_128", 1_000, 128, 101),
    DatasetSpec("A2", "bench_a2_5k_128", 5_000, 128, 102),
    DatasetSpec("A3", "bench_a3_10k_128", 10_000, 128, 103),
    DatasetSpec("B1", "bench_b1_2k_128", 2_000, 128, 201),
    DatasetSpec("B2", "bench_b2_2k_384", 2_000, 384, 202),
    DatasetSpec("B3", "bench_b3_2k_768", 2_000, 768, 203),
)


def generate_queries(num_queries: int, dimension: int, seed_offset: int) -> np.ndarray:
    """Match Step 15.6.16B deterministic query vectors exactly."""
    rng = np.random.Generator(np.random.PCG64(FIXED_SEED + 10_000 + seed_offset))
    queries = rng.normal(0.0, 1.0, size=(num_queries, dimension)).astype(np.float64)
    for idx in np.where(np.max(np.abs(queries), axis=1) == 0.0)[0]:
        queries[idx, 0] = 1.0
    return queries


def format_pgvector_literal(vec_f32: np.ndarray) -> str:
    return "[" + ",".join(repr(float(x)) for x in vec_f32) + "]"


def load_source_vectors_readonly(
    vf_engine: Engine,
    tenant_id: Any,
    collection_name: str,
    expected_dim: int,
) -> tuple[list[str], np.ndarray]:
    """Load exact float64 vectors from vectorforge_benchmark in READ ONLY transaction."""
    ids: list[str] = []
    rows_vals: list[list[float]] = []
    with vf_engine.connect() as conn:
        conn.execute(text("BEGIN READ ONLY"))
        try:
            col_id = conn.execute(
                select(CollectionRecord.id).where(
                    CollectionRecord.tenant_id == tenant_id,
                    CollectionRecord.name == collection_name,
                )
            ).scalar_one()
            last_id: str | None = None
            while True:
                stmt = (
                    select(VectorRecord.vector_id, VectorRecord.values)
                    .where(VectorRecord.collection_id == col_id)
                    .order_by(VectorRecord.vector_id.asc())
                    .limit(500)
                )
                if last_id is not None:
                    stmt = stmt.where(VectorRecord.vector_id > last_id)
                batch = conn.execute(stmt).all()
                if not batch:
                    break
                for vid, vals in batch:
                    ids.append(str(vid))
                    rows_vals.append([float(x) for x in vals])
                last_id = str(batch[-1][0])
                if len(batch) < 500:
                    break
            conn.execute(text("COMMIT"))
        except Exception:
            conn.execute(text("ROLLBACK"))
            raise

    matrix = np.asarray(rows_vals, dtype=np.float64)
    if matrix.shape != (len(ids), expected_dim):
        raise AssertionError(
            f"Unexpected matrix shape {matrix.shape} for {collection_name}"
        )
    return ids, matrix


def oracle_metric_topk(
    vector_ids: Sequence[str],
    matrix64: np.ndarray,
    query64: np.ndarray,
    metric: str,
    k: int,
    *,
    quantize_float32: bool,
) -> tuple[list[tuple[str, float]], dict[str, int]]:
    """Independent scalar/NumPy exact oracle (float64 accumulation)."""
    conversion_stats = {"underflowed_to_zero": 0, "overflowed": 0, "non_finite": 0}
    if quantize_float32:
        with np.errstate(over="ignore", under="ignore", invalid="ignore"):
            m32 = matrix64.astype(np.float32)
            q32 = query64.astype(np.float32)
        conversion_stats["underflowed_to_zero"] = int(
            np.sum((matrix64 != 0.0) & (m32 == 0.0)) + np.sum((query64 != 0.0) & (q32 == 0.0))
        )
        conversion_stats["overflowed"] = int(np.sum(np.isinf(m32)) + np.sum(np.isinf(q32)))
        conversion_stats["non_finite"] = int(np.sum(~np.isfinite(m32)) + np.sum(~np.isfinite(q32)))
        m_acc = m32.astype(np.float64)
        q_acc = q32.astype(np.float64)
    else:
        m_acc = matrix64.astype(np.float64, copy=False)
        q_acc = query64.astype(np.float64, copy=False)

    if metric == "cosine":
        prep = prepare_cosine_query(q_acc)
        q_max = float(np.max(np.abs(q_acc)))
        m_max = np.max(np.abs(m_acc), axis=1)
        if np.any(m_max == 0.0):
            raise ValueError("Candidate matrix contains zero vector for cosine")
        m_scaled = m_acc / m_max[:, np.newaxis]
        m_norms = np.linalg.norm(m_scaled, axis=1)
        sims = np.clip((m_scaled @ (q_acc / q_max)) / (m_norms * prep.norm), -1.0, 1.0)
        dists = 1.0 - sims
    elif metric == "euclidean":
        dists = np.linalg.norm(m_acc - q_acc, axis=1)
    elif metric == "manhattan":
        dists = np.sum(np.abs(m_acc - q_acc), axis=1)
    else:
        raise ValueError(f"Unsupported metric: {metric}")

    order = sorted(
        range(len(vector_ids)),
        key=lambda i: (float(dists[i]), vector_ids[i]),
    )
    return [(vector_ids[i], float(dists[i])) for i in order[:k]], conversion_stats


def pgvector_metric_search(
    pgv_engine: Engine,
    collection_name: str,
    dimension: int,
    metric: str,
    query_literal: str,
    k: int,
) -> list[tuple[str, float]]:
    table = ALLOWED_PGV_TABLES[dimension]
    op = METRIC_OPERATORS[metric]
    stmt = text(
        f"""
        SELECT vector_id, (embedding {op} CAST(:q AS vector({dimension}))) AS distance
        FROM {table}
        WHERE collection_name = :col
        ORDER BY distance ASC, vector_id COLLATE "C" ASC
        LIMIT :k
        """
    )
    with pgv_engine.connect() as conn:
        rows = conn.execute(
            stmt, {"q": query_literal, "col": collection_name, "k": k}
        ).all()
    return [(str(r[0]), float(r[1])) for r in rows]


def count_pairwise_inversions(got_ids: list[str], ref_ids: list[str]) -> int:
    """Count out-of-order pairs among IDs common to got_ids and ref_ids."""
    ref_pos = {vid: idx for idx, vid in enumerate(ref_ids)}
    common_positions = [ref_pos[vid] for vid in got_ids if vid in ref_pos]
    inv = 0
    for i in range(len(common_positions)):
        for j in range(i + 1, len(common_positions)):
            if common_positions[i] > common_positions[j]:
                inv += 1
    return inv


def compare_pair(
    got: list[tuple[str, float]],
    ref: list[tuple[str, float]],
) -> dict[str, Any]:
    got_ids = [x[0] for x in got]
    ref_ids = [x[0] for x in ref]
    k = len(ref_ids)
    recall = len(set(got_ids) & set(ref_ids)) / k if k else 1.0
    exact_order = got_ids == ref_ids
    inversions = count_pairwise_inversions(got_ids, ref_ids)
    ref_map = dict(ref)
    abs_diffs = [abs(g[1] - ref_map[g[0]]) for g in got if g[0] in ref_map]
    rel_diffs = [
        abs(g[1] - ref_map[g[0]]) / abs(ref_map[g[0]])
        for g in got
        if g[0] in ref_map and abs(ref_map[g[0]]) > 1e-12
    ]
    non_finite_count = sum(1 for _, d in got if not np.isfinite(d))
    return {
        "recall": recall,
        "exact_order": exact_order,
        "rank_inversions": inversions,
        "max_abs_diff": max(abs_diffs) if abs_diffs else 0.0,
        "max_rel_diff": max(rel_diffs) if rel_diffs else 0.0,
        "non_finite_count": non_finite_count,
    }


def evaluate_tie_and_zero_controls(
    pgv_engine: Engine,
    vf_engine: Engine,
    vf_service: VectorSearchService,
    tenant_id: Any,
) -> dict[str, Any]:
    ids_tie, mat_tie = load_source_vectors_readonly(
        vf_engine, tenant_id, "bench_tie_fixture", 16
    )
    q_ones = np.ones(16, dtype=np.float64)
    q_zero = np.zeros(16, dtype=np.float64)
    q_ones_lit = format_pgvector_literal(q_ones.astype(np.float32))
    q_zero_lit = format_pgvector_literal(q_zero.astype(np.float32))

    out: dict[str, Any] = {"tie_fixture_by_metric": {}, "zero_query_by_metric": {}}
    for metric in ("cosine", "euclidean", "manhattan"):
        ref_a, _ = oracle_metric_topk(
            ids_tie, mat_tie, q_ones, metric, 8, quantize_float32=False
        )
        ref_c = pgvector_metric_search(
            pgv_engine, "bench_tie_fixture", 16, metric, q_ones_lit, 8
        )
        vf_res = vf_service.search(
            "bench_tie_fixture", q_ones.tolist(), k=8, metric=metric, tenant_id=tenant_id
        )
        vf_pairs = [(r.vector_id, float(r.distance)) for r in vf_res]
        out["tie_fixture_by_metric"][metric] = {
            "vectorforge_matches_oracle": [x[0] for x in vf_pairs] == [x[0] for x in ref_a],
            "pgvector_matches_oracle": [x[0] for x in ref_c] == [x[0] for x in ref_a],
            "ordered_ids_pgvector": [x[0] for x in ref_c],
            "max_abs_diff": max(abs(a[1] - c[1]) for a, c in zip(ref_a, ref_c)),
        }

        # Zero query behavior against bench_tie_fixture
        try:
            vf_zero = vf_service.search(
                "bench_tie_fixture", q_zero.tolist(), k=8, metric=metric, tenant_id=tenant_id
            )
            vf_zero_info: dict[str, Any] = {
                "accepted": True,
                "ids": [r.vector_id for r in vf_zero],
                "error": None,
            }
        except Exception as exc:
            vf_zero_info = {"accepted": False, "ids": None, "error": f"{type(exc).__name__}: {exc}"}

        pgv_zero = pgvector_metric_search(
            pgv_engine, "bench_tie_fixture", 16, metric, q_zero_lit, 8
        )
        out["zero_query_by_metric"][metric] = {
            "vectorforge": vf_zero_info,
            "pgvector": {
                "accepted": True,
                "non_finite_count": sum(1 for _, d in pgv_zero if not np.isfinite(d)),
                "top3": [(vid, str(d)) for vid, d in pgv_zero[:3]],
            },
        }
    return out


def run_metric_parity(
    metric: str,
    pgv_engine: Engine,
    vf_engine: Engine,
    vf_service: VectorSearchService,
    tenant_id: Any,
    csv_rows: list[dict[str, Any]],
) -> dict[str, Any]:
    report: dict[str, Any] = {
        "metric": metric,
        "operator": METRIC_OPERATORS[metric],
        "executed_at_utc": datetime.now(UTC).isoformat(),
        "datasets": {},
    }

    for spec in DATASETS:
        print(f"[{metric.upper()}] Loading {spec.collection_name}...", flush=True)
        ids, matrix64 = load_source_vectors_readonly(
            vf_engine, tenant_id, spec.collection_name, spec.dimension
        )
        queries = generate_queries(10, spec.dimension, spec.seed_offset)
        k_values = [10, 50] if spec.scenario_id in ("A3", "B3") else [10]
        ds_report: dict[str, Any] = {
            "collection_name": spec.collection_name,
            "vector_count": spec.vector_count,
            "dimension": spec.dimension,
            "k_results": {},
        }

        # Spot-check query 0 against VectorSearchService to confirm oracle == production search
        q0_vf = vf_service.search(
            spec.collection_name,
            queries[0].tolist(),
            k=k_values[0],
            metric=metric,
            tenant_id=tenant_id,
        )
        q0_oracle, _ = oracle_metric_topk(
            ids, matrix64, queries[0], metric, k_values[0], quantize_float32=False
        )
        ds_report["vectorforge_oracle_spotcheck_q0"] = {
            "exact_id_match": [r.vector_id for r in q0_vf] == [x[0] for x in q0_oracle],
            "max_abs_diff": max(
                abs(r.distance - o[1]) for r, o in zip(q0_vf, q0_oracle)
            ),
        }

        for k in k_values:
            ca_list, cb_list, ba_list = [], [], []
            conv_totals = {"underflowed_to_zero": 0, "overflowed": 0, "non_finite": 0}
            for q in queries:
                q_lit = format_pgvector_literal(q.astype(np.float32))
                ref_a, _ = oracle_metric_topk(
                    ids, matrix64, q, metric, k, quantize_float32=False
                )
                ref_b, c_stats = oracle_metric_topk(
                    ids, matrix64, q, metric, k, quantize_float32=True
                )
                ref_c = pgvector_metric_search(
                    pgv_engine, spec.collection_name, spec.dimension, metric, q_lit, k
                )
                for key in conv_totals:
                    conv_totals[key] += c_stats[key]
                ca_list.append(compare_pair(ref_c, ref_a))
                cb_list.append(compare_pair(ref_c, ref_b))
                ba_list.append(compare_pair(ref_b, ref_a))

            def _agg(items: list[dict[str, Any]]) -> dict[str, Any]:
                return {
                    "min_recall": min(x["recall"] for x in items),
                    "mean_recall": statistics.fmean(x["recall"] for x in items),
                    "exact_order_matches": sum(1 for x in items if x["exact_order"]),
                    "queries_with_rank_changes": sum(
                        1 for x in items if not x["exact_order"]
                    ),
                    "total_pairwise_inversions": sum(
                        x["rank_inversions"] for x in items
                    ),
                    "max_abs_distance_diff": max(x["max_abs_diff"] for x in items),
                    "max_rel_distance_diff": max(x["max_rel_diff"] for x in items),
                    "invalid_result_count": sum(
                        x["non_finite_count"] for x in items
                    ),
                }

            agg_ca = _agg(ca_list)
            agg_cb = _agg(cb_list)
            agg_ba = _agg(ba_list)
            ds_report["k_results"][f"k_{k}"] = {
                "num_queries": len(queries),
                "k": k,
                "float32_conversion_totals": conv_totals,
                "pgvector_vs_float64_oracle": agg_ca,
                "pgvector_vs_float32_oracle": agg_cb,
                "float32_oracle_vs_float64_oracle": agg_ba,
            }
            for pair_label, agg in (
                ("pgvector_vs_float64", agg_ca),
                ("pgvector_vs_float32", agg_cb),
                ("float32_vs_float64", agg_ba),
            ):
                csv_rows.append(
                    {
                        "metric": metric,
                        "scenario_id": spec.scenario_id,
                        "collection_name": spec.collection_name,
                        "vector_count": spec.vector_count,
                        "dimension": spec.dimension,
                        "k": k,
                        "num_queries": len(queries),
                        "comparison": pair_label,
                        "min_recall": agg["min_recall"],
                        "mean_recall": round(agg["mean_recall"], 6),
                        "exact_order_matches": agg["exact_order_matches"],
                        "queries_with_rank_changes": agg["queries_with_rank_changes"],
                        "total_pairwise_inversions": agg["total_pairwise_inversions"],
                        "max_abs_distance_diff": agg["max_abs_distance_diff"],
                        "max_rel_distance_diff": agg["max_rel_distance_diff"],
                        "invalid_result_count": agg["invalid_result_count"],
                    }
                )

        report["datasets"][spec.scenario_id] = ds_report
        del ids, matrix64
        gc.collect()

    return report


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Evaluate Euclidean, Manhattan, and Cosine exact parity across float64, float32, and pgvector."
    )
    parser.add_argument("--env-file", type=Path, default=DEFAULT_ENV_FILE)
    parser.add_argument("--secret-dir", type=Path, default=DEFAULT_SECRET_DIR)
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR)
    args = parser.parse_args()

    args.out_dir.mkdir(parents=True, exist_ok=True)
    env = {k: v for k, v in dotenv_values(args.env_file).items() if v is not None}
    app_pw = (args.secret_dir / "runtime_password.txt").read_text(encoding="ascii").strip()

    pgv_url = URL.create(
        drivername="postgresql+psycopg",
        username="vectorforge_pgvector_app",
        password=app_pw,
        host="127.0.0.1",
        port=5436,
        database="vectorforge_pgvector_experiment",
    )

    vf_engine = create_db_engine(
        env["DATABASE_URL"], pool_size=3, max_overflow=2, pool_timeout=5.0
    )
    vf_sf = create_session_factory(vf_engine)
    vf_service = VectorSearchService(vf_sf)
    pgv_engine = create_engine(
        pgv_url, pool_size=3, max_overflow=2, pool_timeout=5.0, pool_pre_ping=True
    )

    csv_rows: list[dict[str, Any]] = []
    try:
        with vf_sf() as s:
            tenant_id = s.execute(
                select(TenantRecord.id).where(TenantRecord.name == BENCHMARK_TENANT_NAME)
            ).scalar_one()

        controls = evaluate_tie_and_zero_controls(
            pgv_engine, vf_engine, vf_service, tenant_id
        )

        euclidean_report = run_metric_parity(
            "euclidean", pgv_engine, vf_engine, vf_service, tenant_id, csv_rows
        )
        euclidean_report["tie_and_zero_controls"] = {
            "tie_fixture": controls["tie_fixture_by_metric"]["euclidean"],
            "zero_query": controls["zero_query_by_metric"]["euclidean"],
        }

        manhattan_report = run_metric_parity(
            "manhattan", pgv_engine, vf_engine, vf_service, tenant_id, csv_rows
        )
        manhattan_report["tie_and_zero_controls"] = {
            "tie_fixture": controls["tie_fixture_by_metric"]["manhattan"],
            "zero_query": controls["zero_query_by_metric"]["manhattan"],
        }

        cosine_report = run_metric_parity(
            "cosine", pgv_engine, vf_engine, vf_service, tenant_id, csv_rows
        )
        cosine_report["tie_and_zero_controls"] = {
            "tie_fixture": controls["tie_fixture_by_metric"]["cosine"],
            "zero_query": controls["zero_query_by_metric"]["cosine"],
        }

        (args.out_dir / "euclidean_parity.json").write_text(
            json.dumps(euclidean_report, indent=2), encoding="utf-8"
        )
        (args.out_dir / "manhattan_parity.json").write_text(
            json.dumps(manhattan_report, indent=2), encoding="utf-8"
        )
        (args.out_dir / "cosine_compatibility.json").write_text(
            json.dumps(cosine_report, indent=2), encoding="utf-8"
        )

        csv_path = args.out_dir / "metric_ranking_comparison.csv"
        fieldnames = list(csv_rows[0].keys()) if csv_rows else []
        with csv_path.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(csv_rows)

        print(f"Saved metric parity outputs to {args.out_dir}")
    finally:
        pgv_engine.dispose()
        vf_engine.dispose()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
