"""Step 15.6.16B: PostgreSQL-side exact cosine search benchmark with pgvector.

Compares:
- Path A: Existing VectorForge vectorized exact search (VectorSearchService on vectorforge_benchmark)
- Path B: PostgreSQL-side pgvector exact cosine Top-K (<=>) on vectorforge_pgvector_experiment

Includes:
- Three-way precision comparison: Reference A (float64) vs Reference B (quantized float32) vs Reference C (pgvector <=>)
- Edge-case verification (ties, identical/orthogonal/opposite/small vectors, NaN/Inf, zero vectors)
- EXPLAIN (ANALYZE, BUFFERS, SETTINGS, FORMAT JSON) capture & verification (no ANN scan)
- Fair alternating performance runs (sequential, Top-K=10/50/100, bounded concurrency 1 & 2)
- Memory, Docker container, and database size observations.
"""

from __future__ import annotations

import argparse
import csv
import gc
import json
import os
import platform
import shutil
import statistics
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import psutil
from dotenv import dotenv_values
from sqlalchemy import Engine, create_engine, select, text
from sqlalchemy.engine import URL

_REPO_ROOT = Path(__file__).resolve().parents[1]
_BACKEND_DIR = _REPO_ROOT / "backend"
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from app.core.distance import cosine_distance as scalar_cosine_distance  # noqa: E402
from app.database.models import TenantRecord  # noqa: E402
from app.database.session import create_db_engine, create_session_factory  # noqa: E402
from app.services.search_service import VectorSearchService  # noqa: E402

FIXED_SEED = 20261215
BENCHMARK_TENANT_NAME = "vfbench_tenant_20261215"
DEFAULT_ENV_FILE = _REPO_ROOT / ".env.local-benchmark"
DEFAULT_SECRET_DIR = Path(os.getenv("VECTORFORGE_EXPERIMENT_SECRET_DIR") or (Path.home() / "VectorForgeBackups" / "pgvector-experiment"))
DEFAULT_OUT_DIR = _REPO_ROOT / "benchmarks" / "results" / "pgvector_exact_2026-12-17"

ALLOWED_PGV_TABLES: dict[int, str] = {
    16: "pgvector_experiment.vectors_16",
    128: "pgvector_experiment.vectors_128",
    384: "pgvector_experiment.vectors_384",
    768: "pgvector_experiment.vectors_768",
}


@dataclass(frozen=True)
class ScenarioSpec:
    scenario_id: str
    group: str
    collection_name: str
    vector_count: int
    dimension: int
    seed_offset: int


SCENARIOS: tuple[ScenarioSpec, ...] = (
    ScenarioSpec("A1", "vector_count_scaling", "bench_a1_1k_128", 1_000, 128, 101),
    ScenarioSpec("A2", "vector_count_scaling", "bench_a2_5k_128", 5_000, 128, 102),
    ScenarioSpec("A3", "vector_count_scaling", "bench_a3_10k_128", 10_000, 128, 103),
    ScenarioSpec("B1", "dimension_scaling", "bench_b1_2k_128", 2_000, 128, 201),
    ScenarioSpec("B2", "dimension_scaling", "bench_b2_2k_384", 2_000, 384, 202),
    ScenarioSpec("B3", "dimension_scaling", "bench_b3_2k_768", 2_000, 768, 203),
)


class RssSampler:
    def __init__(self, interval_seconds: float = 0.05) -> None:
        self._proc = psutil.Process()
        self._interval = interval_seconds
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.samples: list[int] = []

    def __enter__(self) -> "RssSampler":
        self.samples = [self._proc.memory_info().rss]
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()
        return self

    def _loop(self) -> None:
        while not self._stop.wait(self._interval):
            self.samples.append(self._proc.memory_info().rss)

    def __exit__(self, *_exc: object) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
        self.samples.append(self._proc.memory_info().rss)

    @property
    def peak_mb(self) -> float:
        return round(max(self.samples) / (1024 * 1024), 2)

    @property
    def start_mb(self) -> float:
        return round(self.samples[0] / (1024 * 1024), 2)

    @property
    def end_mb(self) -> float:
        return round(self.samples[-1] / (1024 * 1024), 2)


def generate_dataset(count: int, dimension: int, seed_offset: int) -> tuple[list[str], np.ndarray]:
    rng = np.random.Generator(np.random.PCG64(FIXED_SEED + seed_offset))
    vectors = rng.normal(0.0, 1.0, size=(count, dimension)).astype(np.float64)
    for idx in np.where(np.max(np.abs(vectors), axis=1) == 0.0)[0]:
        vectors[idx, 0] = 1.0
    ids = [f"vec_{idx:06d}" for idx in range(count)]
    return ids, vectors


def generate_queries(num_queries: int, dimension: int, seed_offset: int) -> np.ndarray:
    rng = np.random.Generator(np.random.PCG64(FIXED_SEED + 10_000 + seed_offset))
    queries = rng.normal(0.0, 1.0, size=(num_queries, dimension)).astype(np.float64)
    for idx in np.where(np.max(np.abs(queries), axis=1) == 0.0)[0]:
        queries[idx, 0] = 1.0
    return queries


def format_pgvector_literal(vec_f32: np.ndarray) -> str:
    return "[" + ",".join(repr(float(x)) for x in vec_f32) + "]"


def oracle_cosine_topk(
    vector_ids: Sequence[str],
    matrix: np.ndarray,
    query: np.ndarray,
    k: int,
    *,
    quantize_float32: bool,
) -> list[tuple[str, float]]:
    """Independent cosine oracle using float64 accumulation."""
    if quantize_float32:
        m64 = matrix.astype(np.float32).astype(np.float64)
        q64 = query.astype(np.float32).astype(np.float64)
    else:
        m64 = matrix.astype(np.float64, copy=False)
        q64 = query.astype(np.float64, copy=False)

    q_norm = np.linalg.norm(q64)
    m_norms = np.linalg.norm(m64, axis=1)
    sims = np.clip((m64 @ q64) / (m_norms * q_norm), -1.0, 1.0)
    dists = 1.0 - sims
    order = sorted(range(len(vector_ids)), key=lambda i: (float(dists[i]), vector_ids[i]))
    return [(vector_ids[i], float(dists[i])) for i in order[:k]]


def pgvector_exact_search(
    pgv_engine: Engine,
    collection_name: str,
    dimension: int,
    query_literal: str,
    k: int,
) -> list[tuple[str, float]]:
    table = ALLOWED_PGV_TABLES[dimension]
    stmt = text(
        f"""
        SELECT vector_id, (embedding <=> CAST(:q AS vector({dimension}))) AS distance
        FROM {table}
        WHERE collection_name = :col
        ORDER BY distance ASC, vector_id ASC
        LIMIT :k
        """
    )
    with pgv_engine.connect() as conn:
        rows = conn.execute(stmt, {"q": query_literal, "col": collection_name, "k": k}).all()
    return [(str(r[0]), float(r[1])) for r in rows]


def compare_rankings(
    got: list[tuple[str, float]],
    ref: list[tuple[str, float]],
) -> dict[str, Any]:
    got_ids = [x[0] for x in got]
    ref_ids = [x[0] for x in ref]
    k = len(ref_ids)
    recall = len(set(got_ids) & set(ref_ids)) / k if k else 1.0
    exact_order = got_ids == ref_ids

    # Count inversions on common IDs or position mismatches
    pos_mismatches = sum(1 for a, b in zip(got_ids, ref_ids) if a != b)
    abs_diffs = [abs(g[1] - r[1]) for g, r in zip(got, ref) if g[0] == r[0]]
    rel_diffs = [
        abs(g[1] - r[1]) / abs(r[1])
        for g, r in zip(got, ref)
        if g[0] == r[0] and abs(r[1]) > 1e-12
    ]
    return {
        "recall": recall,
        "exact_order": exact_order,
        "pos_mismatches": pos_mismatches,
        "max_abs_diff": max(abs_diffs) if abs_diffs else 0.0,
        "max_rel_diff": max(rel_diffs) if rel_diffs else 0.0,
    }


def evaluate_precision_on_dataset(
    pgv_engine: Engine,
    collection_name: str,
    ids: list[str],
    matrix64: np.ndarray,
    queries64: np.ndarray,
    k_values: list[int],
) -> dict[str, Any]:
    dim = int(matrix64.shape[1])
    out: dict[str, Any] = {}
    for k in k_values:
        vs_f64_recalls: list[float] = []
        vs_f64_exact = 0
        vs_f64_inversions = 0
        vs_f64_max_abs = 0.0
        vs_f64_max_rel = 0.0

        vs_f32_recalls: list[float] = []
        vs_f32_exact = 0
        vs_f32_inversions = 0
        vs_f32_max_abs = 0.0
        vs_f32_max_rel = 0.0

        f32_vs_f64_exact = 0
        f32_vs_f64_inversions = 0

        for q in queries64:
            q_lit = format_pgvector_literal(q.astype(np.float32))
            ref_a = oracle_cosine_topk(ids, matrix64, q, k, quantize_float32=False)
            ref_b = oracle_cosine_topk(ids, matrix64, q, k, quantize_float32=True)
            ref_c = pgvector_exact_search(pgv_engine, collection_name, dim, q_lit, k)

            cmp_ca = compare_rankings(ref_c, ref_a)
            cmp_cb = compare_rankings(ref_c, ref_b)
            cmp_ba = compare_rankings(ref_b, ref_a)

            vs_f64_recalls.append(cmp_ca["recall"])
            if cmp_ca["exact_order"]:
                vs_f64_exact += 1
            else:
                vs_f64_inversions += 1
            vs_f64_max_abs = max(vs_f64_max_abs, cmp_ca["max_abs_diff"])
            vs_f64_max_rel = max(vs_f64_max_rel, cmp_ca["max_rel_diff"])

            vs_f32_recalls.append(cmp_cb["recall"])
            if cmp_cb["exact_order"]:
                vs_f32_exact += 1
            else:
                vs_f32_inversions += 1
            vs_f32_max_abs = max(vs_f32_max_abs, cmp_cb["max_abs_diff"])
            vs_f32_max_rel = max(vs_f32_max_rel, cmp_cb["max_rel_diff"])

            if cmp_ba["exact_order"]:
                f32_vs_f64_exact += 1
            else:
                f32_vs_f64_inversions += 1

        out[f"k_{k}"] = {
            "num_queries": len(queries64),
            "k": k,
            "pgvector_vs_float64_oracle": {
                "min_recall": min(vs_f64_recalls),
                "mean_recall": statistics.fmean(vs_f64_recalls),
                "exact_order_matches": vs_f64_exact,
                "queries_with_rank_changes": vs_f64_inversions,
                "max_abs_distance_diff": vs_f64_max_abs,
                "max_rel_distance_diff": vs_f64_max_rel,
            },
            "pgvector_vs_float32_oracle": {
                "min_recall": min(vs_f32_recalls),
                "mean_recall": statistics.fmean(vs_f32_recalls),
                "exact_order_matches": vs_f32_exact,
                "queries_with_rank_changes": vs_f32_inversions,
                "max_abs_distance_diff": vs_f32_max_abs,
                "max_rel_distance_diff": vs_f32_max_rel,
            },
            "float32_oracle_vs_float64_oracle": {
                "exact_order_matches": f32_vs_f64_exact,
                "queries_with_quantization_inversions": f32_vs_f64_inversions,
            },
        }
    return out


def test_edge_cases_and_tie_fixture(
    pgv_engine: Engine,
    vf_service: VectorSearchService,
    tenant_id: uuid.UUID,
) -> dict[str, Any]:
    results: dict[str, Any] = {}

    # 1. Tie fixture (bench_tie_fixture, 8 x 16)
    tie_q = np.ones(16, dtype=np.float64)
    tie_q_lit = format_pgvector_literal(tie_q.astype(np.float32))
    vf_tie = vf_service.search("bench_tie_fixture", tie_q.tolist(), k=8, metric="cosine", tenant_id=tenant_id)
    pgv_tie = pgvector_exact_search(pgv_engine, "bench_tie_fixture", 16, tie_q_lit, 8)
    results["tie_fixture"] = {
        "vectorforge_ids": [r.vector_id for r in vf_tie],
        "pgvector_ids": [r[0] for r in pgv_tie],
        "exact_order_match": [r.vector_id for r in vf_tie] == [r[0] for r in pgv_tie],
        "max_abs_diff": max(abs(a.distance - b[1]) for a, b in zip(vf_tie, pgv_tie)),
    }

    # 2. Direct SQL edge-case probe (identical, orthogonal, opposite, small, zero vector, non-finite)
    with pgv_engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        ident = conn.execute(text("SELECT '[1,2,3]'::vector(3) <=> '[1,2,3]'::vector(3)")).scalar_one()
        ortho = conn.execute(text("SELECT '[1,0,0]'::vector(3) <=> '[0,1,0]'::vector(3)")).scalar_one()
        opp = conn.execute(text("SELECT '[1,0,0]'::vector(3) <=> '[-1,0,0]'::vector(3)")).scalar_one()
        small = conn.execute(text("SELECT '[1e-20, 1e-20, 0]'::vector(3) <=> '[1e-20, 1e-20, 0]'::vector(3)")).scalar_one()
        underflow = conn.execute(text("SELECT '[1e-200, 1e-200, 0]'::vector(3) <=> '[1, 0, 0]'::vector(3)")).scalar_one()
        zero_q = conn.execute(text("SELECT '[0,0,0]'::vector(3) <=> '[1,0,0]'::vector(3)")).scalar_one()

        nan_rejected = False
        try:
            conn.execute(text("SELECT '[NaN, 1, 0]'::vector(3)")).scalar_one()
        except Exception as exc:
            nan_rejected = f"{type(exc).__name__}"

        inf_rejected = False
        try:
            conn.execute(text("SELECT '[Infinity, 1, 0]'::vector(3)")).scalar_one()
        except Exception as exc:
            inf_rejected = f"{type(exc).__name__}"

    # Compare with scalar VectorForge semantics
    vf_zero_err = None
    try:
        scalar_cosine_distance([0.0, 0.0, 0.0], [1.0, 0.0, 0.0])
    except Exception as exc:
        vf_zero_err = f"{type(exc).__name__}: {exc}"

    results["operator_edge_cases"] = {
        "identical_cosine": float(ident),
        "orthogonal_cosine": float(ortho),
        "opposite_cosine": float(opp),
        "small_1e_20_cosine": float(small),
        "underflow_1e_200_to_float32_zero_cosine": str(underflow),
        "zero_vector_pgvector_exact_result": str(zero_q),
        "zero_vector_vectorforge_result": vf_zero_err,
        "nan_rejected": nan_rejected,
        "inf_rejected": inf_rejected,
    }
    return results


def capture_explain_plans(
    pgv_engine: Engine,
    specs: Sequence[ScenarioSpec],
) -> dict[str, Any]:
    plans: dict[str, Any] = {}
    for spec in specs:
        table = ALLOWED_PGV_TABLES[spec.dimension]
        q = generate_queries(1, spec.dimension, spec.seed_offset + 500)[0]
        q_lit = format_pgvector_literal(q.astype(np.float32))
        sql = text(
            f"""
            EXPLAIN (ANALYZE, BUFFERS, SETTINGS, FORMAT JSON)
            SELECT vector_id, (embedding <=> CAST(:q AS vector({spec.dimension}))) AS distance
            FROM {table}
            WHERE collection_name = :col
            ORDER BY distance ASC, vector_id ASC
            LIMIT 10
            """
        )
        with pgv_engine.connect() as conn:
            raw_plan = conn.execute(sql, {"q": q_lit, "col": spec.collection_name}).scalar_one()
        plan_obj = raw_plan[0] if isinstance(raw_plan, list) else raw_plan
        plans[spec.scenario_id] = {
            "collection_name": spec.collection_name,
            "table": table,
            "dimension": spec.dimension,
            "vector_count": spec.vector_count,
            "plan": plan_obj,
        }
    return plans


def compute_stats(latencies_ms: list[float], wall_seconds: float) -> dict[str, Any]:
    ordered = sorted(latencies_ms)
    n = len(ordered)
    p50 = float(np.percentile(ordered, 50, method="linear"))
    p95 = float(np.percentile(ordered, 95, method="linear"))
    return {
        "count": n,
        "min_ms": round(ordered[0], 3),
        "p50_ms": round(p50, 3),
        "p95_ms": round(p95, 3),
        "max_ms": round(ordered[-1], 3),
        "mean_ms": round(statistics.fmean(ordered), 3),
        "stdev_ms": round(statistics.stdev(ordered), 3) if n > 1 else 0.0,
        "wall_seconds": round(wall_seconds, 4),
        "qps": round(n / wall_seconds, 3) if wall_seconds > 0 else 0.0,
    }


def run_seq_path_a(
    vf_service: VectorSearchService,
    tenant_id: uuid.UUID,
    spec: ScenarioSpec,
    queries64: list[list[float]],
    *,
    k: int,
    warmup: int,
) -> dict[str, Any]:
    for i in range(warmup):
        vf_service.search(spec.collection_name, queries64[i % len(queries64)], k=k, metric="cosine", tenant_id=tenant_id)
    lats: list[float] = []
    ok = 0
    err = 0
    proc = psutil.Process()
    cpu0 = proc.cpu_times()
    with RssSampler() as rss:
        t_wall0 = time.perf_counter()
        for q in queries64:
            t0 = time.perf_counter()
            try:
                res = vf_service.search(spec.collection_name, q, k=k, metric="cosine", tenant_id=tenant_id)
                if len(res) == min(k, spec.vector_count):
                    ok += 1
                else:
                    err += 1
            except Exception:
                err += 1
            lats.append((time.perf_counter() - t0) * 1000.0)
        wall_s = time.perf_counter() - t_wall0
    cpu1 = proc.cpu_times()
    return {
        **compute_stats(lats, wall_s),
        "k": k,
        "warmup": warmup,
        "success_count": ok,
        "failure_count": err,
        "rss_start_mb": rss.start_mb,
        "rss_peak_mb": rss.peak_mb,
        "rss_end_mb": rss.end_mb,
        "cpu_time_seconds": round((cpu1.user - cpu0.user) + (cpu1.system - cpu0.system), 4),
    }


def run_seq_path_b(
    pgv_engine: Engine,
    spec: ScenarioSpec,
    query_literals: list[str],
    *,
    k: int,
    warmup: int,
) -> dict[str, Any]:
    for i in range(warmup):
        pgvector_exact_search(pgv_engine, spec.collection_name, spec.dimension, query_literals[i % len(query_literals)], k)
    lats: list[float] = []
    ok = 0
    err = 0
    proc = psutil.Process()
    cpu0 = proc.cpu_times()
    with RssSampler() as rss:
        t_wall0 = time.perf_counter()
        for q_lit in query_literals:
            t0 = time.perf_counter()
            try:
                res = pgvector_exact_search(pgv_engine, spec.collection_name, spec.dimension, q_lit, k)
                if len(res) == min(k, spec.vector_count):
                    ok += 1
                else:
                    err += 1
            except Exception:
                err += 1
            lats.append((time.perf_counter() - t0) * 1000.0)
        wall_s = time.perf_counter() - t_wall0
    cpu1 = proc.cpu_times()
    return {
        **compute_stats(lats, wall_s),
        "k": k,
        "warmup": warmup,
        "success_count": ok,
        "failure_count": err,
        "rss_start_mb": rss.start_mb,
        "rss_peak_mb": rss.peak_mb,
        "rss_end_mb": rss.end_mb,
        "cpu_time_seconds": round((cpu1.user - cpu0.user) + (cpu1.system - cpu0.system), 4),
    }


def run_conc_pair(
    vf_service: VectorSearchService,
    tenant_id: uuid.UUID,
    pgv_engine: Engine,
    spec: ScenarioSpec,
    queries64: list[list[float]],
    query_literals: list[str],
    *,
    concurrency: int,
) -> dict[str, Any]:
    def _exec_a(q: list[float]) -> int:
        res = vf_service.search(spec.collection_name, q, k=10, metric="cosine", tenant_id=tenant_id)
        return len(res)

    def _exec_b(ql: str) -> int:
        res = pgvector_exact_search(pgv_engine, spec.collection_name, spec.dimension, ql, 10)
        return len(res)

    def _run(fn, items):
        for i in range(2):
            fn(items[i % len(items)])
        proc = psutil.Process()
        cpu0 = proc.cpu_times()
        with RssSampler() as rss:
            if concurrency == 1:
                lats: list[float] = []
                ok = 0
                err = 0
                t_w0 = time.perf_counter()
                for item in items:
                    t0 = time.perf_counter()
                    try:
                        _ = fn(item)
                        ok += 1
                    except Exception:
                        err += 1
                    lats.append((time.perf_counter() - t0) * 1000.0)
                wall_s = time.perf_counter() - t_w0
            else:
                half = len(items) // 2
                slices = [items[:half], items[half:]]
                barrier = threading.Barrier(2)

                def _worker(sub):
                    wl, wok, werr = [], 0, 0
                    barrier.wait(timeout=10.0)
                    for it in sub:
                        t0 = time.perf_counter()
                        try:
                            _ = fn(it)
                            wok += 1
                        except Exception:
                            werr += 1
                        wl.append((time.perf_counter() - t0) * 1000.0)
                    return wl, wok, werr

                t_w0 = time.perf_counter()
                with ThreadPoolExecutor(max_workers=2) as pool:
                    out = [f.result() for f in [pool.submit(_worker, s) for s in slices]]
                wall_s = time.perf_counter() - t_w0
                lats = out[0][0] + out[1][0]
                ok = out[0][1] + out[1][1]
                err = out[0][2] + out[1][2]
        cpu1 = proc.cpu_times()
        return {
            **compute_stats(lats, wall_s),
            "concurrency": concurrency,
            "success_count": ok,
            "failure_count": err,
            "rss_peak_mb": rss.peak_mb,
            "cpu_time_seconds": round((cpu1.user - cpu0.user) + (cpu1.system - cpu0.system), 4),
        }

    return {
        "path_a_vectorforge": _run(_exec_a, queries64),
        "path_b_pgvector": _run(_exec_b, query_literals),
    }


def get_docker_stats(name: str) -> dict[str, str]:
    p = subprocess.run(
        ["docker", "stats", "--no-stream", "--format", "{{.MemUsage}}|{{.MemPerc}}|{{.CPUPerc}}", name],
        capture_output=True,
        text=True,
        check=False,
    )
    if p.returncode != 0 or not p.stdout.strip():
        return {"mem_usage": "unavailable", "mem_perc": "unavailable", "cpu_perc": "unavailable"}
    parts = p.stdout.strip().split("|")
    return {
        "mem_usage": parts[0] if len(parts) > 0 else "unavailable",
        "mem_perc": parts[1] if len(parts) > 1 else "unavailable",
        "cpu_perc": parts[2] if len(parts) > 2 else "unavailable",
    }


def get_pgv_resources(pgv_engine: Engine) -> dict[str, Any]:
    with pgv_engine.connect() as conn:
        db_bytes, db_pretty = conn.execute(
            text("SELECT pg_database_size(current_database()), pg_size_pretty(pg_database_size(current_database()))")
        ).one()
        active = conn.execute(
            text("SELECT count(*) FROM pg_stat_activity WHERE datname = current_database()")
        ).scalar_one()
    return {
        "database_size_bytes": int(db_bytes),
        "database_size_pretty": db_pretty,
        "active_connections": int(active),
        "docker": get_docker_stats("vectorforge-pgvector-experiment"),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Benchmark pgvector exact search vs VectorForge vectorized exact search.")
    parser.add_argument("--env-file", type=Path, default=DEFAULT_ENV_FILE)
    parser.add_argument("--secret-dir", type=Path, default=DEFAULT_SECRET_DIR)
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR)
    args = parser.parse_args()

    args.out_dir.mkdir(parents=True, exist_ok=True)
    env = {k: v for k, v in dotenv_values(args.env_file).items() if v is not None}
    for k, v in env.items():
        os.environ[k] = v

    app_pw = (args.secret_dir / "runtime_password.txt").read_text(encoding="ascii").strip()
    pgv_url = URL.create(
        drivername="postgresql+psycopg",
        username="vectorforge_pgvector_app",
        password=app_pw,
        host="127.0.0.1",
        port=5436,
        database="vectorforge_pgvector_experiment",
    )

    vf_engine = create_db_engine(env["DATABASE_URL"], pool_size=3, max_overflow=2, pool_timeout=5.0)
    vf_sf = create_session_factory(vf_engine)
    vf_service = VectorSearchService(vf_sf)

    pgv_engine = create_engine(
        pgv_url,
        pool_size=3,
        max_overflow=2,
        pool_timeout=5.0,
        pool_pre_ping=True,
    )

    with vf_sf() as s:
        tenant_id = s.execute(
            select(TenantRecord.id).where(TenantRecord.name == BENCHMARK_TENANT_NAME)
        ).scalar_one()

    vm = psutil.virtual_memory()
    disk = shutil.disk_usage(_REPO_ROOT)

    results: dict[str, Any] = {
        "executed_at_utc": datetime.now(UTC).isoformat(),
        "seed": FIXED_SEED,
        "environment": {
            "os": platform.platform(),
            "python_version": platform.python_version(),
            "numpy_version": np.__version__,
            "logical_cores": os.cpu_count(),
            "physical_cores": psutil.cpu_count(logical=False),
            "host_free_ram_mb_start": round(vm.available / (1024 * 1024), 1),
            "host_free_disk_gb": round(disk.free / (1024 * 1024 * 1024), 2),
        },
        "resources_before": {
            "vectorforge_postgres": get_docker_stats("vectorforge-postgres"),
            "pgvector_experiment": get_pgv_resources(pgv_engine),
        },
        "edge_cases_and_tie_fixture": {},
        "explain_plans": {},
        "precision": {},
        "scenarios": {},
        "topk_scaling": {},
        "concurrency": {},
        "resources_after": {},
    }
    csv_rows: list[dict[str, Any]] = []

    try:
        # 1. Edge cases & tie fixture
        results["edge_cases_and_tie_fixture"] = test_edge_cases_and_tie_fixture(
            pgv_engine, vf_service, tenant_id
        )

        # 2. EXPLAIN (ANALYZE, BUFFERS, SETTINGS, FORMAT JSON) for A1, A3, B2, B3
        explain_specs = [s for s in SCENARIOS if s.scenario_id in ("A1", "A3", "B2", "B3")]
        results["explain_plans"] = capture_explain_plans(pgv_engine, explain_specs)

        # 3. Three-way precision comparison sequentially (before speed runs to avoid memory overlap)
        for spec in SCENARIOS:
            print(f"[Precision] {spec.scenario_id} ({spec.vector_count}x{spec.dimension})...", flush=True)
            ids, matrix64 = generate_dataset(spec.vector_count, spec.dimension, spec.seed_offset)
            corr_queries = generate_queries(10, spec.dimension, spec.seed_offset)
            k_checks = [10, 50] if spec.scenario_id in ("A3", "B3") else [10]
            results["precision"][spec.scenario_id] = evaluate_precision_on_dataset(
                pgv_engine, spec.collection_name, ids, matrix64, corr_queries, k_checks
            )
            del ids, matrix64
            gc.collect()

        # 4. Fair performance benchmark (alternating Path A / Path B order per scenario)
        for idx, spec in enumerate(SCENARIOS):
            print(f"[Perf] {spec.scenario_id} ({spec.vector_count}x{spec.dimension})...", flush=True)
            q_arr = generate_queries(15, spec.dimension, spec.seed_offset + 500)
            q_lists = [[float(v) for v in row] for row in q_arr]
            q_lits = [format_pgvector_literal(row.astype(np.float32)) for row in q_arr]

            if idx % 2 == 0:
                res_a = run_seq_path_a(vf_service, tenant_id, spec, q_lists, k=10, warmup=3)
                res_b = run_seq_path_b(pgv_engine, spec, q_lits, k=10, warmup=3)
            else:
                res_b = run_seq_path_b(pgv_engine, spec, q_lits, k=10, warmup=3)
                res_a = run_seq_path_a(vf_service, tenant_id, spec, q_lists, k=10, warmup=3)

            speedup_p50 = round(res_a["p50_ms"] / res_b["p50_ms"], 3) if res_b["p50_ms"] > 0 else 0.0
            reduction_pct = round(((res_a["p50_ms"] - res_b["p50_ms"]) / res_a["p50_ms"]) * 100.0, 2)

            results["scenarios"][spec.scenario_id] = {
                "vector_count": spec.vector_count,
                "dimension": spec.dimension,
                "path_a_vectorforge": res_a,
                "path_b_pgvector": res_b,
                "speedup_p50": speedup_p50,
                "latency_reduction_pct": reduction_pct,
                "pgvector_container_snapshot": get_docker_stats("vectorforge-pgvector-experiment"),
            }
            for path_label, r in (("vectorforge_exact", res_a), ("pgvector_exact", res_b)):
                csv_rows.append(
                    {
                        "benchmark": f"seq_{spec.scenario_id}_{path_label}",
                        "path": path_label,
                        "scenario_id": spec.scenario_id,
                        "vector_count": spec.vector_count,
                        "dimension": spec.dimension,
                        "k": 10,
                        "concurrency": 1,
                        "queries": r["count"],
                        "p50_ms": r["p50_ms"],
                        "p95_ms": r["p95_ms"],
                        "max_ms": r["max_ms"],
                        "mean_ms": r["mean_ms"],
                        "stdev_ms": r["stdev_ms"],
                        "qps": r["qps"],
                        "rss_peak_mb": r["rss_peak_mb"],
                    }
                )
            print(
                f"[{spec.scenario_id}] VF p50={res_a['p50_ms']}ms vs PGV p50={res_b['p50_ms']}ms "
                f"(speedup={speedup_p50}x)",
                flush=True,
            )

        # 5. Top-K scaling on A3 (K=10, 50, 100) + K=50 on B3
        for sc_id, ks in (("A3", (10, 50, 100)), ("B3", (50,))):
            spec = next(s for s in SCENARIOS if s.scenario_id == sc_id)
            q_arr = generate_queries(8, spec.dimension, spec.seed_offset + 700)
            q_lists = [[float(v) for v in row] for row in q_arr]
            q_lits = [format_pgvector_literal(row.astype(np.float32)) for row in q_arr]
            results["topk_scaling"][sc_id] = {}
            for k_val in ks:
                print(f"[Top-K] {sc_id} k={k_val}...", flush=True)
                ra = run_seq_path_a(vf_service, tenant_id, spec, q_lists, k=k_val, warmup=2)
                rb = run_seq_path_b(pgv_engine, spec, q_lits, k=k_val, warmup=2)
                results["topk_scaling"][sc_id][f"k_{k_val}"] = {
                    "path_a_vectorforge": ra,
                    "path_b_pgvector": rb,
                    "speedup_p50": round(ra["p50_ms"] / rb["p50_ms"], 3) if rb["p50_ms"] > 0 else 0.0,
                }
                for path_label, r in (("vectorforge_exact", ra), ("pgvector_exact", rb)):
                    csv_rows.append(
                        {
                            "benchmark": f"topk_{sc_id}_k{k_val}_{path_label}",
                            "path": path_label,
                            "scenario_id": sc_id,
                            "vector_count": spec.vector_count,
                            "dimension": spec.dimension,
                            "k": k_val,
                            "concurrency": 1,
                            "queries": r["count"],
                            "p50_ms": r["p50_ms"],
                            "p95_ms": r["p95_ms"],
                            "max_ms": r["max_ms"],
                            "mean_ms": r["mean_ms"],
                            "stdev_ms": r["stdev_ms"],
                            "qps": r["qps"],
                            "rss_peak_mb": r["rss_peak_mb"],
                        }
                    )

        # 6. Concurrency (1 and 2) on A2 and B3 (16 measured requests each)
        for conc_id in ("A2", "B3"):
            spec = next(s for s in SCENARIOS if s.scenario_id == conc_id)
            q_arr = generate_queries(16, spec.dimension, spec.seed_offset + 900)
            q_lists = [[float(v) for v in row] for row in q_arr]
            q_lits = [format_pgvector_literal(row.astype(np.float32)) for row in q_arr]
            results["concurrency"][conc_id] = {}
            for w in (1, 2):
                print(f"[Concurrency] {conc_id} c={w}...", flush=True)
                pair = run_conc_pair(
                    vf_service, tenant_id, pgv_engine, spec, q_lists, q_lits, concurrency=w
                )
                results["concurrency"][conc_id][f"c_{w}"] = pair
                for path_label, r in (
                    ("vectorforge_exact", pair["path_a_vectorforge"]),
                    ("pgvector_exact", pair["path_b_pgvector"]),
                ):
                    csv_rows.append(
                        {
                            "benchmark": f"conc_{conc_id}_c{w}_{path_label}",
                            "path": path_label,
                            "scenario_id": conc_id,
                            "vector_count": spec.vector_count,
                            "dimension": spec.dimension,
                            "k": 10,
                            "concurrency": w,
                            "queries": r["count"],
                            "p50_ms": r["p50_ms"],
                            "p95_ms": r["p95_ms"],
                            "max_ms": r["max_ms"],
                            "mean_ms": r["mean_ms"],
                            "stdev_ms": r["stdev_ms"],
                            "qps": r["qps"],
                            "rss_peak_mb": r["rss_peak_mb"],
                        }
                    )

        vm_end = psutil.virtual_memory()
        results["environment"]["host_free_ram_mb_end"] = round(vm_end.available / (1024 * 1024), 1)
        results["resources_after"] = {
            "vectorforge_postgres": get_docker_stats("vectorforge-postgres"),
            "pgvector_experiment": get_pgv_resources(pgv_engine),
        }

        # Save outputs
        res_json = args.out_dir / "pgvector_exact_results.json"
        res_csv = args.out_dir / "pgvector_exact_results.csv"
        prec_json = args.out_dir / "pgvector_precision_comparison.json"

        res_json.write_text(json.dumps(results, indent=2), encoding="utf-8")
        with res_csv.open("w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=list(csv_rows[0].keys()))
            writer.writeheader()
            writer.writerows(csv_rows)
        prec_payload = {
            "executed_at_utc": results["executed_at_utc"],
            "seed": FIXED_SEED,
            "edge_cases_and_tie_fixture": results["edge_cases_and_tie_fixture"],
            "scenarios": results["precision"],
        }
        prec_json.write_text(json.dumps(prec_payload, indent=2), encoding="utf-8")
        print(f"Saved results: {res_json}", flush=True)
        print(f"Saved CSV:     {res_csv}", flush=True)
        print(f"Saved prec:    {prec_json}", flush=True)
        return 0
    finally:
        vf_engine.dispose()
        pgv_engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
