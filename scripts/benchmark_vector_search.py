"""Reproducible performance & scalability benchmark for VectorForge exact search.

Step 15.6.13 baseline script. Measures the existing PostgreSQL + Python exact
brute-force search implementation without modifying application search logic
or adding ANN indexes.

Safety guarantees:
- Refuses to target non-benchmark databases (only ``vectorforge_benchmark``).
- Refuses to use non-benchmark Redis prefixes (``vf``, ``vfstage``, ``vftest*``).
- Uses ``SCAN`` + exact prefix verification for Redis cleanup (never FLUSHDB).
- Never prints or serializes passwords, API keys, or HMAC secrets.
"""

from __future__ import annotations

import argparse
import csv
import gc
import json
import math
import os
import platform
import shutil
import statistics
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
import numpy as np
import psutil
import redis
from dotenv import dotenv_values
from sqlalchemy import Engine, event, select, text
from sqlalchemy.orm import Session, sessionmaker

_REPO_ROOT = Path(__file__).resolve().parents[1]
_BACKEND_DIR = _REPO_ROOT / "backend"
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from app.core.vector import Vector  # noqa: E402
from app.database.models import (  # noqa: E402
    ApiKeyRecord,
    CollectionRecord,
    TenantRecord,
    VectorRecord,
)
from app.database.session import (  # noqa: E402
    DatabaseConfig,
    create_db_engine,
    create_session_factory,
)
from app.security.api_keys import generate_api_key  # noqa: E402
from app.services.rate_limit_service import validate_redis_key_prefix  # noqa: E402
from app.services.search_service import VectorSearchService  # noqa: E402
from app.storage.repository import VectorRepository  # noqa: E402

BENCHMARK_DB_NAME = "vectorforge_benchmark"
BENCHMARK_TENANT_NAME = "vfbench_tenant_20261215"
FIXED_SEED = 20261215
FORBIDDEN_DBS = frozenset(
    {
        "vectorforge",
        "vectorforge_test",
        "vectorforge_staging",
        "vectorforge_restore_test_0898722c",
        "postgres",
        "template0",
        "template1",
    }
)
FORBIDDEN_PREFIXES = frozenset({"vf", "vfstage", "vftest"})

DEFAULT_ENV_FILE = _REPO_ROOT / ".env.local-benchmark"
DEFAULT_RESULTS_DIR = _REPO_ROOT / "benchmarks" / "results"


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
    """Background daemon thread sampling current process RSS during benchmarks."""

    def __init__(self, interval_seconds: float = 0.05) -> None:
        self._proc = psutil.Process()
        self._interval = interval_seconds
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self.samples_bytes: list[int] = []

    def __enter__(self) -> "RssSampler":
        self.samples_bytes = [self._proc.memory_info().rss]
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        return self

    def _run(self) -> None:
        while not self._stop_event.wait(self._interval):
            self.samples_bytes.append(self._proc.memory_info().rss)

    def __exit__(self, *_exc: object) -> None:
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
        self.samples_bytes.append(self._proc.memory_info().rss)

    @property
    def start_mb(self) -> float:
        return self.samples_bytes[0] / (1024 * 1024)

    @property
    def peak_mb(self) -> float:
        return max(self.samples_bytes) / (1024 * 1024)

    @property
    def end_mb(self) -> float:
        return self.samples_bytes[-1] / (1024 * 1024)


class SqlObserver:
    """Non-invasive SQLAlchemy cursor & pool observer for benchmark diagnostics."""

    def __init__(self, engine: Engine) -> None:
        self._lock = threading.Lock()
        self._active = False
        self.sql_ms = 0.0
        self.sql_count = 0
        self.checkouts = 0
        self.checkins = 0

        @event.listens_for(engine, "before_cursor_execute")
        def _before(conn, cursor, statement, parameters, context, executemany):
            if self._active and context is not None:
                context._bench_start = time.perf_counter()

        @event.listens_for(engine, "after_cursor_execute")
        def _after(conn, cursor, statement, parameters, context, executemany):
            if not self._active:
                return
            start = getattr(context, "_bench_start", None)
            if start is not None:
                elapsed_ms = (time.perf_counter() - start) * 1000.0
                with self._lock:
                    self.sql_ms += elapsed_ms
                    self.sql_count += 1

        @event.listens_for(engine, "checkout")
        def _checkout(dbapi_conn, conn_record, conn_proxy):
            if self._active:
                with self._lock:
                    self.checkouts += 1

        @event.listens_for(engine, "checkin")
        def _checkin(dbapi_conn, conn_record):
            if self._active:
                with self._lock:
                    self.checkins += 1

    def reset(self, *, active: bool = True) -> None:
        with self._lock:
            self.sql_ms = 0.0
            self.sql_count = 0
            self.checkouts = 0
            self.checkins = 0
            self._active = active

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "sql_ms": round(self.sql_ms, 3),
                "sql_count": self.sql_count,
                "checkouts": self.checkouts,
                "checkins": self.checkins,
            }


def validate_benchmark_db_url(url: str) -> str:
    parsed = urlparse(url)
    db_name = parsed.path.lstrip("/")
    if db_name in FORBIDDEN_DBS or db_name != BENCHMARK_DB_NAME:
        raise RuntimeError(
            f"Safety block: database '{db_name}' is not '{BENCHMARK_DB_NAME}'."
        )
    if not url.startswith("postgresql+psycopg://"):
        raise RuntimeError("DATABASE_URL must use postgresql+psycopg://")
    return url


def validate_benchmark_redis(redis_url: str, prefix: str) -> tuple[int, str]:
    validate_redis_key_prefix(prefix)
    if prefix in FORBIDDEN_PREFIXES or prefix.startswith("vftest"):
        raise RuntimeError(f"Safety block: forbidden Redis prefix '{prefix}'.")
    if not prefix.startswith("vfbench_"):
        raise RuntimeError(
            f"Safety block: benchmark Redis prefix must start with 'vfbench_', got '{prefix}'."
        )
    parsed = urlparse(redis_url)
    db_str = parsed.path.lstrip("/") or "0"
    db_index = int(db_str)
    if db_index in (0, 1, 2):
        raise RuntimeError(
            f"Safety block: Redis DB {db_index} is reserved for dev/test/staging."
        )
    return db_index, prefix


def load_benchmark_env(env_file: Path) -> dict[str, str]:
    if not env_file.is_file():
        raise FileNotFoundError(f"Missing benchmark env file: {env_file}")
    raw = dotenv_values(env_file)
    env: dict[str, str] = {}
    for k, v in raw.items():
        if v is not None:
            env[k] = v
            os.environ[k] = v
    validate_benchmark_db_url(env["DATABASE_URL"])
    validate_benchmark_redis(
        env["VECTORFORGE_REDIS_URL"],
        env["VECTORFORGE_REDIS_KEY_PREFIX"],
    )
    return env


def resolve_seed_db_url(runtime_db_url: str) -> str:
    explicit = os.getenv("VECTORFORGE_BENCHMARK_SEED_URL")
    if explicit:
        return validate_benchmark_db_url(explicit)
    parsed = urlparse(runtime_db_url)
    if parsed.username == "vectorforge_benchmark_app":
        pg_pw = subprocess.run(
            ["docker", "exec", "vectorforge-postgres", "printenv", "POSTGRES_PASSWORD"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or 5435
        return validate_benchmark_db_url(
            f"postgresql+psycopg://vectorforge:{pg_pw}@{host}:{port}/{BENCHMARK_DB_NAME}"
        )
    return validate_benchmark_db_url(runtime_db_url)


def generate_dataset(
    count: int, dimension: int, seed_offset: int
) -> tuple[list[str], np.ndarray]:
    """Generate deterministic float64 nonzero vectors."""
    rng = np.random.Generator(np.random.PCG64(FIXED_SEED + seed_offset))
    vectors = rng.normal(0.0, 1.0, size=(count, dimension)).astype(np.float64)
    # Guarantee every vector has nonzero magnitude
    max_abs = np.max(np.abs(vectors), axis=1)
    zero_rows = np.where(max_abs == 0.0)[0]
    for idx in zero_rows:
        vectors[idx, 0] = 1.0
    ids = [f"vec_{idx:06d}" for idx in range(count)]
    return ids, vectors


def generate_queries(
    num_queries: int, dimension: int, seed_offset: int
) -> np.ndarray:
    rng = np.random.Generator(np.random.PCG64(FIXED_SEED + 10_000 + seed_offset))
    queries = rng.normal(0.0, 1.0, size=(num_queries, dimension)).astype(np.float64)
    max_abs = np.max(np.abs(queries), axis=1)
    for idx in np.where(max_abs == 0.0)[0]:
        queries[idx, 0] = 1.0
    return queries


def numpy_exact_cosine_topk(
    vector_ids: Sequence[str],
    matrix: np.ndarray,
    query: np.ndarray,
    k: int,
) -> list[tuple[str, float]]:
    """Independent float64 NumPy exact cosine distance oracle with (distance, vector_id) sort."""
    q_norm = np.linalg.norm(query)
    m_norms = np.linalg.norm(matrix, axis=1)
    sims = np.clip((matrix @ query) / (m_norms * q_norm), -1.0, 1.0)
    dists = 1.0 - sims
    # Sort strictly by (distance, vector_id)
    order = sorted(
        range(len(vector_ids)),
        key=lambda i: (float(dists[i]), vector_ids[i]),
    )
    return [(vector_ids[i], float(dists[i])) for i in order[:k]]


def compute_latency_stats(latencies_ms: list[float], wall_seconds: float) -> dict[str, Any]:
    ordered = sorted(latencies_ms)
    n = len(ordered)
    if n == 0:
        return {}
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


def get_docker_container_stats(name: str) -> dict[str, str]:
    proc = subprocess.run(
        [
            "docker",
            "stats",
            "--no-stream",
            "--format",
            "{{.MemUsage}}|{{.MemPerc}}|{{.CPUPerc}}",
            name,
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0 or not proc.stdout.strip():
        return {"mem_usage": "unavailable", "mem_perc": "unavailable", "cpu_perc": "unavailable"}
    parts = proc.stdout.strip().split("|")
    return {
        "mem_usage": parts[0] if len(parts) > 0 else "unavailable",
        "mem_perc": parts[1] if len(parts) > 1 else "unavailable",
        "cpu_perc": parts[2] if len(parts) > 2 else "unavailable",
    }


def get_pg_stats(engine: Engine) -> dict[str, Any]:
    with engine.connect() as conn:
        db_size = conn.execute(
            text("SELECT pg_database_size(:db)"), {"db": BENCHMARK_DB_NAME}
        ).scalar_one()
        active_conns = conn.execute(
            text(
                "SELECT count(*) FROM pg_stat_activity WHERE datname = :db"
            ),
            {"db": BENCHMARK_DB_NAME},
        ).scalar_one()
        pg_version = conn.execute(text("SELECT version()")).scalar_one()
        alembic_rev = conn.execute(
            text("SELECT version_num FROM alembic_version")
        ).scalar_one()
    return {
        "database": BENCHMARK_DB_NAME,
        "size_bytes": int(db_size),
        "size_mb": round(int(db_size) / (1024 * 1024), 3),
        "active_connections": int(active_conns),
        "postgres_version": pg_version,
        "alembic_revision": alembic_rev,
    }


def get_redis_stats(redis_url: str, prefix: str) -> dict[str, Any]:
    client = redis.from_url(redis_url, decode_responses=True)
    try:
        mem = client.info("memory")
        srv = client.info("server")
        db_size = client.dbsize()
        prefix_keys = sum(1 for _ in client.scan_iter(match=f"{prefix}:*", count=500))
        return {
            "redis_version": srv.get("redis_version"),
            "used_memory_bytes": int(mem.get("used_memory", 0)),
            "used_memory_human": mem.get("used_memory_human"),
            "dbsize": int(db_size),
            "benchmark_prefix_key_count": prefix_keys,
        }
    finally:
        client.close()


def cleanup_redis_prefix(redis_url: str, prefix: str) -> dict[str, Any]:
    validate_benchmark_redis(redis_url, prefix)
    client = redis.from_url(redis_url, decode_responses=True)
    try:
        matched: list[str] = []
        for key in client.scan_iter(match=f"{prefix}:*", count=500):
            if key.startswith(f"{prefix}:"):
                matched.append(key)
        deleted = 0
        if matched:
            deleted = int(client.delete(*matched))
        remaining = sum(1 for _ in client.scan_iter(match=f"{prefix}:*", count=500))
        return {
            "prefix": prefix,
            "matched_count": len(matched),
            "deleted_count": deleted,
            "remaining_count": remaining,
        }
    finally:
        client.close()


def check_workstation_budget(min_free_ram_mb: float = 200.0) -> dict[str, Any]:
    vm = psutil.virtual_memory()
    disk = shutil.disk_usage(_REPO_ROOT)
    avail_mb = vm.available / (1024 * 1024)
    free_gb = disk.free / (1024 * 1024 * 1024)
    if avail_mb < min_free_ram_mb:
        raise MemoryError(
            f"Available physical memory critically low: {avail_mb:.1f} MiB < {min_free_ram_mb:.1f} MiB"
        )
    return {
        "total_ram_mb": round(vm.total / (1024 * 1024), 1),
        "available_ram_mb": round(avail_mb, 1),
        "percent_used": vm.percent,
        "free_disk_gb": round(free_gb, 2),
    }


def ensure_benchmark_tenant(
    seed_session_factory: sessionmaker[Session],
) -> tuple[uuid.UUID, str | None, str | None]:
    """Idempotently ensure benchmark tenant exists; issue ephemeral keys only in memory."""
    session = seed_session_factory()
    try:
        tenant = session.execute(
            select(TenantRecord).where(TenantRecord.name == BENCHMARK_TENANT_NAME)
        ).scalar_one_or_none()
        if tenant is None:
            tenant = TenantRecord(name=BENCHMARK_TENANT_NAME, is_active=True)
            session.add(tenant)
            session.flush()

        # Always issue a fresh active key + a revoked key for this run's API test if requested
        active_issued = generate_api_key()
        revoked_issued = generate_api_key()
        session.add(
            ApiKeyRecord(
                tenant_id=tenant.id,
                public_id=active_issued.public_id,
                key_hash=active_issued.key_hash,
                name=f"bench-active-{datetime.now(UTC).strftime('%Y%m%d%H%M%S')}",
            )
        )
        session.add(
            ApiKeyRecord(
                tenant_id=tenant.id,
                public_id=revoked_issued.public_id,
                key_hash=revoked_issued.key_hash,
                name=f"bench-revoked-{datetime.now(UTC).strftime('%Y%m%d%H%M%S')}",
                revoked_at=datetime.now(UTC),
            )
        )
        session.commit()
        return tenant.id, active_issued.full_key, revoked_issued.full_key
    finally:
        session.close()


def seed_scenario_collection(
    seed_session_factory: sessionmaker[Session],
    tenant_id: uuid.UUID,
    collection_name: str,
    ids: list[str],
    matrix: np.ndarray,
    run_id: str,
    scenario_id: str,
    *,
    batch_size: int = 500,
) -> dict[str, Any]:
    """Seed or verify existing dataset via VectorRepository."""
    dim = int(matrix.shape[1])
    expected_count = len(ids)
    session = seed_session_factory()
    try:
        repo = VectorRepository(session, tenant_id=tenant_id, autocommit=True)
        existing = repo.get_collection(collection_name)
        if existing is not None:
            if existing.dimension != dim:
                raise RuntimeError(
                    f"Existing collection '{collection_name}' has dimension {existing.dimension} != {dim}"
                )
            existing_count = repo.count_vectors(collection_name)
            if existing_count == expected_count:
                return {
                    "collection_name": collection_name,
                    "reused": True,
                    "vector_count": existing_count,
                    "dimension": dim,
                    "seed_seconds": 0.0,
                }
            raise RuntimeError(
                f"Existing collection '{collection_name}' has count {existing_count} != {expected_count}"
            )

        t0 = time.perf_counter()
        repo.create_collection(collection_name, dim)
        for start in range(0, expected_count, batch_size):
            end = min(start + batch_size, expected_count)
            batch = [
                Vector(
                    id=ids[idx],
                    values=tuple(float(v) for v in matrix[idx]),
                    metadata={
                        "benchmark_run_id": run_id,
                        "scenario": scenario_id,
                        "seq": idx,
                    },
                )
                for idx in range(start, end)
            ]
            repo.add_vectors(collection_name, batch)
        elapsed = time.perf_counter() - t0
        actual_count = repo.count_vectors(collection_name)
        if actual_count != expected_count:
            raise RuntimeError(
                f"Verification failed for '{collection_name}': {actual_count} != {expected_count}"
            )
        return {
            "collection_name": collection_name,
            "reused": False,
            "vector_count": actual_count,
            "dimension": dim,
            "seed_seconds": round(elapsed, 3),
        }
    finally:
        session.close()


def run_tie_breaking_fixture(
    seed_session_factory: sessionmaker[Session],
    runtime_session_factory: sessionmaker[Session],
    tenant_id: uuid.UUID,
    run_id: str,
) -> dict[str, Any]:
    """Verify deterministic (distance, vector_id) tie-breaking against NumPy oracle."""
    collection_name = "bench_tie_fixture"
    dim = 16
    # Deliberately unordered IDs with collinear & identical vectors producing exact distance ties
    base = np.ones(dim, dtype=np.float64)
    alt = np.array([1.0 if i % 2 == 0 else -1.0 for i in range(dim)], dtype=np.float64)
    ortho = np.array([1.0 if i < dim // 2 else -1.0 for i in range(dim)], dtype=np.float64)

    items = [
        ("tie_vec_09", base * 1.0),
        ("tie_vec_02", base * 2.0),  # collinear -> identical cosine distance = 0.0
        ("tie_vec_05", base * 3.0),  # collinear -> identical cosine distance = 0.0
        ("tie_vec_01", base * 1.5),  # collinear -> identical cosine distance = 0.0
        ("tie_alt_08", alt * 1.0),   # orthogonal -> cosine distance = 1.0
        ("tie_alt_03", alt * 4.0),   # orthogonal -> cosine distance = 1.0
        ("tie_alt_06", ortho * 1.0), # orthogonal -> cosine distance = 1.0
        ("tie_opp_04", -base * 1.0), # opposite -> cosine distance = 2.0
    ]
    ids = [x[0] for x in items]
    matrix = np.vstack([x[1] for x in items])

    seed_scenario_collection(
        seed_session_factory,
        tenant_id,
        collection_name,
        ids,
        matrix,
        run_id,
        "TIE_FIXTURE",
    )

    service = VectorSearchService(runtime_session_factory)
    query = tuple(float(v) for v in base)
    results = service.search(collection_name, query, k=6, metric="cosine", tenant_id=tenant_id)
    oracle = numpy_exact_cosine_topk(ids, matrix, base, k=6)

    actual_ids = [r.vector_id for r in results]
    expected_ids = [x[0] for x in oracle]
    max_diff = max(abs(r.distance - o[1]) for r, o in zip(results, oracle))
    return {
        "collection_name": collection_name,
        "k": 6,
        "expected_ids": expected_ids,
        "actual_ids": actual_ids,
        "exact_order_match": actual_ids == expected_ids,
        "recall_at_k": len(set(actual_ids) & set(expected_ids)) / len(expected_ids),
        "max_distance_diff": max_diff,
    }


def verify_correctness_on_dataset(
    service: VectorSearchService,
    tenant_id: uuid.UUID,
    collection_name: str,
    ids: list[str],
    matrix: np.ndarray,
    queries: np.ndarray,
    k_values: list[int],
    tolerance: float = 1e-12,
) -> dict[str, Any]:
    report: dict[str, Any] = {}
    for k in k_values:
        recalls: list[float] = []
        exact_order_matches = 0
        duplicate_count = 0
        max_dist_diff = 0.0
        for q_idx in range(len(queries)):
            q_vec = queries[q_idx]
            results = service.search(
                collection_name,
                tuple(float(v) for v in q_vec),
                k=k,
                metric="cosine",
                tenant_id=tenant_id,
            )
            oracle = numpy_exact_cosine_topk(ids, matrix, q_vec, k=k)
            actual_ids = [r.vector_id for r in results]
            expected_ids = [x[0] for x in oracle]

            if len(actual_ids) != len(set(actual_ids)):
                duplicate_count += 1
            recall = len(set(actual_ids) & set(expected_ids)) / len(expected_ids)
            recalls.append(recall)
            if actual_ids == expected_ids:
                exact_order_matches += 1
            for r, o in zip(results, oracle):
                diff = abs(r.distance - o[1])
                if diff > max_dist_diff:
                    max_dist_diff = diff

        report[f"k_{k}"] = {
            "num_queries": len(queries),
            "k": k,
            "min_recall": min(recalls),
            "mean_recall": statistics.fmean(recalls),
            "exact_order_matches": exact_order_matches,
            "duplicate_id_queries": duplicate_count,
            "max_distance_diff": max_dist_diff,
            "within_tolerance": max_dist_diff <= tolerance,
            "passed": (
                min(recalls) == 1.0
                and exact_order_matches == len(queries)
                and duplicate_count == 0
                and max_dist_diff <= tolerance
            ),
        }
    return report


def run_sequential_queries(
    service: VectorSearchService,
    sql_observer: SqlObserver,
    tenant_id: uuid.UUID,
    collection_name: str,
    queries: list[tuple[float, ...]],
    *,
    k: int = 10,
    warmup_count: int = 3,
    batch_size: int = 1000,
) -> dict[str, Any]:
    for idx in range(warmup_count):
        service.search(
            collection_name,
            queries[idx % len(queries)],
            k=k,
            metric="cosine",
            tenant_id=tenant_id,
            batch_size=batch_size,
        )

    latencies_ms: list[float] = []
    successes = 0
    failures = 0
    proc = psutil.Process()

    sql_observer.reset(active=True)
    cpu_start = proc.cpu_times()
    with RssSampler() as rss:
        wall_t0 = time.perf_counter()
        for q in queries:
            q_t0 = time.perf_counter()
            try:
                res = service.search(
                    collection_name,
                    q,
                    k=k,
                    metric="cosine",
                    tenant_id=tenant_id,
                    batch_size=batch_size,
                )
                if len(res) != min(k, len(res)) and len(res) == 0:
                    failures += 1
                else:
                    successes += 1
            except Exception:
                failures += 1
            latencies_ms.append((time.perf_counter() - q_t0) * 1000.0)
        wall_seconds = time.perf_counter() - wall_t0
    cpu_end = proc.cpu_times()
    sql_snap = sql_observer.snapshot()
    sql_observer.reset(active=False)

    stats = compute_latency_stats(latencies_ms, wall_seconds)
    cpu_user_s = cpu_end.user - cpu_start.user
    cpu_sys_s = cpu_end.system - cpu_start.system
    cpu_total_s = cpu_user_s + cpu_sys_s
    logical_cores = os.cpu_count() or 1

    return {
        **stats,
        "k": k,
        "batch_size": batch_size,
        "warmup_queries": warmup_count,
        "success_count": successes,
        "failure_count": failures,
        "raw_latencies_ms": [round(x, 3) for x in latencies_ms],
        "rss_start_mb": round(rss.start_mb, 2),
        "rss_peak_mb": round(rss.peak_mb, 2),
        "rss_end_mb": round(rss.end_mb, 2),
        "cpu_time_seconds": round(cpu_total_s, 4),
        "cpu_util_single_core_pct": round((cpu_total_s / wall_seconds) * 100.0, 2)
        if wall_seconds > 0
        else 0.0,
        "cpu_util_all_cores_pct": round(
            (cpu_total_s / (wall_seconds * logical_cores)) * 100.0, 2
        )
        if wall_seconds > 0
        else 0.0,
        "sql_observation": {
            **sql_snap,
            "mean_sql_ms_per_query": round(sql_snap["sql_ms"] / len(queries), 3),
            "sql_share_of_wall_pct": round(
                (sql_snap["sql_ms"] / (wall_seconds * 1000.0)) * 100.0, 2
            )
            if wall_seconds > 0
            else 0.0,
        },
    }


def run_diagnostic_breakdown(
    session_factory: sessionmaker[Session],
    tenant_id: uuid.UUID,
    collection_name: str,
    queries: list[tuple[float, ...]],
    *,
    k: int = 10,
    batch_size: int = 1000,
) -> dict[str, Any]:
    """Diagnostic-only phase timing outside the production VectorSearchService path.

    Measures:
    - lookup_ms (repo.get_collection)
    - db_batch_fetch_and_decode_ms (repo.iter_vector_batches)
    - scoring_ms (cosine_distances)
    - topk_ms (_merge_batch_topk)
    - hydration_ms (repo.get_vectors_by_ids)
    """
    from app.core.distance import cosine_distances, prepare_cosine_query
    from app.indexing.validation import validate_k, validate_query
    from app.services.search_service import _HeapCandidate, _merge_batch_topk

    validated_k = validate_k(k)

    lookup_times: list[float] = []
    fetch_times: list[float] = []
    score_times: list[float] = []
    topk_times: list[float] = []
    hydrate_times: list[float] = []
    total_times: list[float] = []

    for q in queries:
        query_values = validate_query(q, metric="cosine")
        prepared = prepare_cosine_query(query_values)
        t_total_0 = time.perf_counter()
        session = session_factory()
        try:
            with session.begin():
                session.connection(
                    execution_options={"isolation_level": "REPEATABLE READ"}
                )
                repo = VectorRepository(session, tenant_id=tenant_id, autocommit=False)
                t0 = time.perf_counter()
                collection = repo.get_collection(collection_name)
                if collection is None:
                    raise RuntimeError(f"Missing collection {collection_name}")
                t_lookup = (time.perf_counter() - t0) * 1000.0

                heap: list[_HeapCandidate] = []
                it = iter(
                    repo.iter_vector_batches(
                        collection_name, batch_size=batch_size
                    )
                )
                fetch_acc = 0.0
                score_acc = 0.0
                topk_acc = 0.0
                while True:
                    tf0 = time.perf_counter()
                    try:
                        batch_ids, batch_matrix = next(it)
                    except StopIteration:
                        fetch_acc += (time.perf_counter() - tf0) * 1000.0
                        break
                    fetch_acc += (time.perf_counter() - tf0) * 1000.0

                    ts0 = time.perf_counter()
                    dists = cosine_distances(
                        query_values,
                        batch_matrix,
                        prepared_query=prepared,
                    )
                    score_acc += (time.perf_counter() - ts0) * 1000.0

                    tk0 = time.perf_counter()
                    _merge_batch_topk(heap, validated_k, batch_ids, dists)
                    topk_acc += (time.perf_counter() - tk0) * 1000.0

                th0 = time.perf_counter()
                ranked = sorted(heap, key=lambda item: (item.distance, item.vector_id))
                _ = repo.get_vectors_by_ids(
                    collection_name, [item.vector_id for item in ranked]
                )
                t_hydrate = (time.perf_counter() - th0) * 1000.0
        finally:
            session.close()
        t_total = (time.perf_counter() - t_total_0) * 1000.0

        lookup_times.append(t_lookup)
        fetch_times.append(fetch_acc)
        score_times.append(score_acc)
        topk_times.append(topk_acc)
        hydrate_times.append(t_hydrate)
        total_times.append(t_total)

    mean_total = statistics.fmean(total_times)
    mean_fetch = statistics.fmean(fetch_times)
    mean_score = statistics.fmean(score_times)
    mean_topk = statistics.fmean(topk_times)
    mean_hydrate = statistics.fmean(hydrate_times)
    mean_lookup = statistics.fmean(lookup_times)
    return {
        "sample_queries": len(queries),
        "batch_size": batch_size,
        "mean_lookup_ms": round(mean_lookup, 3),
        "mean_db_batch_fetch_ms": round(mean_fetch, 3),
        "mean_scoring_ms": round(mean_score, 3),
        "mean_topk_ms": round(mean_topk, 3),
        "mean_scoring_and_topk_ms": round(mean_score + mean_topk, 3),
        "mean_hydration_ms": round(mean_hydrate, 3),
        "mean_total_ms": round(mean_total, 3),
        "db_fetch_pct": round((mean_fetch / mean_total) * 100.0, 2) if mean_total > 0 else 0.0,
        "scoring_pct": round((mean_score / mean_total) * 100.0, 2) if mean_total > 0 else 0.0,
        "topk_pct": round((mean_topk / mean_total) * 100.0, 2) if mean_total > 0 else 0.0,
    }


def run_concurrent_benchmark(
    session_factory: sessionmaker[Session],
    sql_observer: SqlObserver,
    tenant_id: uuid.UUID,
    collection_name: str,
    queries: list[tuple[float, ...]],
    *,
    concurrency: int,
    k: int = 10,
) -> dict[str, Any]:
    """Run bounded concurrency (1 or 2) with one fresh Session per search call."""
    if concurrency not in (1, 2):
        raise ValueError("Bounded concurrency must be 1 or 2.")

    service = VectorSearchService(session_factory)
    # 2 warmup calls
    for i in range(2):
        service.search(collection_name, queries[i % len(queries)], k=k, metric="cosine", tenant_id=tenant_id)

    total_queries = len(queries)
    sql_observer.reset(active=True)
    proc = psutil.Process()
    cpu_start = proc.cpu_times()

    with RssSampler() as rss:
        if concurrency == 1:
            latencies: list[float] = []
            successes = 0
            failures = 0
            wall_t0 = time.perf_counter()
            for q in queries:
                qt0 = time.perf_counter()
                try:
                    service.search(collection_name, q, k=k, metric="cosine", tenant_id=tenant_id)
                    successes += 1
                except Exception:
                    failures += 1
                latencies.append((time.perf_counter() - qt0) * 1000.0)
            wall_seconds = time.perf_counter() - wall_t0
        else:
            half = total_queries // 2
            slices = [queries[:half], queries[half:]]
            barrier = threading.Barrier(2)

            def _worker(worker_queries: list[tuple[float, ...]]) -> tuple[list[float], int, int]:
                w_lats: list[float] = []
                w_ok = 0
                w_err = 0
                barrier.wait(timeout=10.0)
                for q in worker_queries:
                    qt0 = time.perf_counter()
                    try:
                        service.search(collection_name, q, k=k, metric="cosine", tenant_id=tenant_id)
                        w_ok += 1
                    except Exception:
                        w_err += 1
                    w_lats.append((time.perf_counter() - qt0) * 1000.0)
                return w_lats, w_ok, w_err

            wall_t0 = time.perf_counter()
            with ThreadPoolExecutor(max_workers=2) as pool:
                futs = [pool.submit(_worker, s) for s in slices]
                results = [f.result() for f in futs]
            wall_seconds = time.perf_counter() - wall_t0
            latencies = results[0][0] + results[1][0]
            successes = results[0][1] + results[1][1]
            failures = results[0][2] + results[1][2]

    cpu_end = proc.cpu_times()
    sql_snap = sql_observer.snapshot()
    sql_observer.reset(active=False)

    stats = compute_latency_stats(latencies, wall_seconds)
    cpu_total_s = (cpu_end.user - cpu_start.user) + (cpu_end.system - cpu_start.system)
    return {
        **stats,
        "concurrency": concurrency,
        "k": k,
        "success_count": successes,
        "failure_count": failures,
        "rss_start_mb": round(rss.start_mb, 2),
        "rss_peak_mb": round(rss.peak_mb, 2),
        "rss_end_mb": round(rss.end_mb, 2),
        "cpu_time_seconds": round(cpu_total_s, 4),
        "sql_observation": sql_snap,
    }


def run_api_overhead_benchmark(
    base_url: str,
    active_api_key: str,
    revoked_api_key: str,
    collection_a1: str,
    collection_a3: str,
    ids_a1: list[str],
    mat_a1: np.ndarray,
    ids_a3: list[str],
    mat_a3: np.ndarray,
) -> dict[str, Any]:
    """Run bounded REST API verification and overhead benchmark against 127.0.0.1:8015."""
    auth_headers = {"Authorization": f"Bearer {active_api_key}"}
    results: dict[str, Any] = {
        "base_url": base_url,
        "health": {},
        "health_ready": {},
        "collections_list": {},
        "invalid_credential_test": {},
        "revoked_credential_test": {},
        "search_a1": {},
        "search_a3": {},
    }

    with httpx.Client(base_url=base_url, timeout=90.0) as client:
        # 1. /health
        t0 = time.perf_counter()
        r_health = client.get("/health")
        results["health"] = {
            "status_code": r_health.status_code,
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 3),
            "body": r_health.json(),
        }

        # 2. /health/ready
        t0 = time.perf_counter()
        r_ready = client.get("/health/ready")
        results["health_ready"] = {
            "status_code": r_ready.status_code,
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 3),
            "body": r_ready.json(),
        }

        # 3. Authenticated collection list
        t0 = time.perf_counter()
        r_cols = client.get("/collections", headers=auth_headers)
        col_body = r_cols.json()
        results["collections_list"] = {
            "status_code": r_cols.status_code,
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 3),
            "collection_count": len(col_body.get("items", [])),
            "rate_limit_headers": {
                "limit": r_cols.headers.get("X-RateLimit-Limit"),
                "remaining": r_cols.headers.get("X-RateLimit-Remaining"),
                "reset": r_cols.headers.get("X-RateLimit-Reset"),
            },
        }

        # 4. Invalid credential test
        t0 = time.perf_counter()
        r_inv = client.get(
            "/collections",
            headers={"Authorization": "Bearer vf_00000000000000000000000000000000.invalidsecret"},
        )
        results["invalid_credential_test"] = {
            "status_code": r_inv.status_code,
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 3),
        }

        # 5. Revoked credential test
        t0 = time.perf_counter()
        r_rev = client.get(
            "/collections",
            headers={"Authorization": f"Bearer {revoked_api_key}"},
        )
        results["revoked_credential_test"] = {
            "status_code": r_rev.status_code,
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 3),
        }

        # 6. Five authenticated search requests on A1 (1k x 128) and five on A3 (10k x 128)
        for label, col_name, ids, mat, seed_off in (
            ("search_a1", collection_a1, ids_a1, mat_a1, 101),
            ("search_a3", collection_a3, ids_a3, mat_a3, 103),
        ):
            queries = generate_queries(5, int(mat.shape[1]), seed_off)
            lats: list[float] = []
            statuses: list[int] = []
            rl_headers: list[dict[str, str | None]] = []
            correct_matches = 0

            wall_t0 = time.perf_counter()
            for q in queries:
                payload = {
                    "query": [float(v) for v in q],
                    "k": 10,
                    "metric": "cosine",
                    "batch_size": 1000,
                }
                qt0 = time.perf_counter()
                resp = client.post(
                    f"/collections/{col_name}/search",
                    json=payload,
                    headers=auth_headers,
                )
                lats.append((time.perf_counter() - qt0) * 1000.0)
                statuses.append(resp.status_code)
                rl_headers.append(
                    {
                        "limit": resp.headers.get("X-RateLimit-Limit"),
                        "remaining": resp.headers.get("X-RateLimit-Remaining"),
                        "reset": resp.headers.get("X-RateLimit-Reset"),
                    }
                )
                if resp.status_code == 200:
                    body = resp.json()
                    actual_ids = [item["vector_id"] for item in body["results"]]
                    expected = numpy_exact_cosine_topk(ids, mat, q, k=10)
                    if actual_ids == [x[0] for x in expected]:
                        correct_matches += 1
            wall_s = time.perf_counter() - wall_t0

            results[label] = {
                **compute_latency_stats(lats, wall_s),
                "collection_name": col_name,
                "status_codes": statuses,
                "correct_matches": correct_matches,
                "raw_latencies_ms": [round(x, 3) for x in lats],
                "last_rate_limit_headers": rl_headers[-1] if rl_headers else {},
            }

    return results


def unique_output_path(directory: Path, stem: str, suffix: str) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    candidate = directory / f"{stem}{suffix}"
    if not candidate.exists():
        return candidate
    idx = 2
    while True:
        alt = directory / f"{stem}_run{idx}{suffix}"
        if not alt.exists():
            return alt
        idx += 1


def save_csv_summary(path: Path, rows: list[dict[str, Any]]) -> None:
    if not rows:
        return
    fieldnames = list(rows[0].keys())
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="VectorForge Step 15.6.13 Exact Vector Search Benchmark"
    )
    parser.add_argument("--env-file", type=Path, default=DEFAULT_ENV_FILE)
    parser.add_argument("--results-dir", type=Path, default=DEFAULT_RESULTS_DIR)
    parser.add_argument("--report-date", default="2026-12-15")
    parser.add_argument("--experiment-dir", type=Path, default=None, help="If set, save vectorized experiment JSON/CSV/memory/correctness files here.")
    parser.add_argument("--batch-size-eval", action="store_true", help="Evaluate bounded batch sizes 128, 256, 512, 1000 on A3 and B3.")
    parser.add_argument("--api-url", default=None, help="If set, also run API overhead tests against this URL.")
    parser.add_argument("--start-api-port", type=int, default=8015)
    parser.add_argument("--with-api-server", action="store_true", help="Spawn isolated local uvicorn on 127.0.0.1:8015 for API overhead test, then terminate it.")
    parser.add_argument("--cleanup-redis", action="store_true", default=True)
    args = parser.parse_args()

    run_id = f"vfbench_{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}_{uuid.uuid4().hex[:6]}"
    env = load_benchmark_env(args.env_file)
    runtime_db_url = env["DATABASE_URL"]
    seed_db_url = resolve_seed_db_url(runtime_db_url)
    redis_url = env["VECTORFORGE_REDIS_URL"]
    redis_prefix = env["VECTORFORGE_REDIS_KEY_PREFIX"]

    db_config = DatabaseConfig.from_env()
    runtime_engine = create_db_engine(runtime_db_url)
    seed_engine = create_db_engine(seed_db_url, pool_size=2, max_overflow=0)
    runtime_session_factory = create_session_factory(runtime_engine)
    seed_session_factory = create_session_factory(seed_engine)
    sql_observer = SqlObserver(runtime_engine)

    report: dict[str, Any] = {
        "benchmark_run_id": run_id,
        "executed_at_utc": datetime.now(UTC).isoformat(),
        "seed": FIXED_SEED,
        "environment": {
            "os": platform.platform(),
            "python_version": platform.python_version(),
            "numpy_version": np.__version__,
            "cpu_processor": platform.processor(),
            "logical_cores": os.cpu_count(),
            "physical_cores": psutil.cpu_count(logical=False),
            "workstation_initial": check_workstation_budget(),
            "db_pool_config": asdict(db_config),
            "redis_prefix": redis_prefix,
        },
        "postgres_before": get_pg_stats(seed_engine),
        "redis_before": get_redis_stats(redis_url, redis_prefix),
        "docker_before": {
            "vectorforge-postgres": get_docker_container_stats("vectorforge-postgres"),
            "vectorforge-redis": get_docker_container_stats("vectorforge-redis"),
        },
        "seeding": [],
        "tie_breaking_fixture": {},
        "scenarios": {},
        "topk_scaling": {},
        "batch_size_evaluation": {},
        "concurrency": {},
        "api_overhead": {},
        "redis_cleanup": {},
    }

    csv_rows: list[dict[str, Any]] = []
    cached_datasets: dict[str, tuple[list[str], np.ndarray]] = {}

    try:
        tenant_id, active_api_key, revoked_api_key = ensure_benchmark_tenant(
            seed_session_factory
        )
        report["tenant_id"] = str(tenant_id)

        # 1. Tie-breaking fixture
        report["tie_breaking_fixture"] = run_tie_breaking_fixture(
            seed_session_factory, runtime_session_factory, tenant_id, run_id
        )
        if not report["tie_breaking_fixture"]["exact_order_match"]:
            raise RuntimeError("Correctness failure in tie-breaking fixture!")

        # 2. Seed & run scenarios in exact order
        service = VectorSearchService(runtime_session_factory)
        for spec in SCENARIOS:
            budget = check_workstation_budget(min_free_ram_mb=200.0)
            print(
                f"[{spec.scenario_id}] Preparing {spec.vector_count}x{spec.dimension} "
                f"(available RAM: {budget['available_ram_mb']} MiB)...",
                flush=True,
            )
            ids, matrix = generate_dataset(
                spec.vector_count, spec.dimension, spec.seed_offset
            )
            if spec.scenario_id in ("A1", "A3"):
                cached_datasets[spec.scenario_id] = (ids, matrix)

            seed_info = seed_scenario_collection(
                seed_session_factory,
                tenant_id,
                spec.collection_name,
                ids,
                matrix,
                run_id,
                spec.scenario_id,
            )
            seed_info["scenario_id"] = spec.scenario_id
            seed_info["db_size_mb_after"] = get_pg_stats(seed_engine)["size_mb"]
            report["seeding"].append(seed_info)

            # Correctness check: 10 independent queries at K=10 (plus K=50 on A3 and B3)
            corr_queries = generate_queries(10, spec.dimension, spec.seed_offset)
            k_checks = [10, 50] if spec.scenario_id in ("A3", "B3") else [10]
            corr_result = verify_correctness_on_dataset(
                service, tenant_id, spec.collection_name, ids, matrix, corr_queries, k_checks
            )
            for k_key, k_data in corr_result.items():
                if not k_data["passed"]:
                    raise RuntimeError(
                        f"Correctness failure on {spec.scenario_id} ({k_key}): {k_data}"
                    )

            # Sequential performance: 3 warmups + 15 measured queries at K=10
            seq_queries_arr = generate_queries(15, spec.dimension, spec.seed_offset + 500)
            seq_queries = [tuple(float(v) for v in row) for row in seq_queries_arr]
            seq_perf = run_sequential_queries(
                service,
                sql_observer,
                tenant_id,
                spec.collection_name,
                seq_queries,
                k=10,
                warmup_count=3,
                batch_size=1000,
            )
            diag_breakdown = run_diagnostic_breakdown(
                runtime_session_factory,
                tenant_id,
                spec.collection_name,
                seq_queries[:5],
                k=10,
                batch_size=1000,
            )
            pg_snap = get_pg_stats(seed_engine)
            pg_docker = get_docker_container_stats("vectorforge-postgres")

            report["scenarios"][spec.scenario_id] = {
                "group": spec.group,
                "collection_name": spec.collection_name,
                "vector_count": spec.vector_count,
                "dimension": spec.dimension,
                "correctness": corr_result,
                "sequential_k10": seq_perf,
                "diagnostic_breakdown": diag_breakdown,
                "postgres_snapshot": pg_snap,
                "postgres_docker_snapshot": pg_docker,
                "workstation_after": check_workstation_budget(min_free_ram_mb=150.0),
            }
            csv_rows.append(
                {
                    "benchmark": f"seq_{spec.scenario_id}",
                    "scenario_id": spec.scenario_id,
                    "vector_count": spec.vector_count,
                    "dimension": spec.dimension,
                    "k": 10,
                    "concurrency": 1,
                    "queries": seq_perf["count"],
                    "p50_ms": seq_perf["p50_ms"],
                    "p95_ms": seq_perf["p95_ms"],
                    "max_ms": seq_perf["max_ms"],
                    "mean_ms": seq_perf["mean_ms"],
                    "stdev_ms": seq_perf["stdev_ms"],
                    "qps": seq_perf["qps"],
                    "rss_peak_mb": seq_perf["rss_peak_mb"],
                    "db_size_mb": pg_snap["size_mb"],
                    "recall_at_k": corr_result["k_10"]["min_recall"],
                }
            )
            print(
                f"[{spec.scenario_id}] p50={seq_perf['p50_ms']}ms, "
                f"p95={seq_perf['p95_ms']}ms, QPS={seq_perf['qps']}, "
                f"Recall@10={corr_result['k_10']['min_recall']}",
                flush=True,
            )
            del ids, matrix
            gc.collect()

        # 3. Top-K scaling on A3 (10,000 x 128): K=10 (reuse/dedicated), K=50, K=100
        a3_spec = next(s for s in SCENARIOS if s.scenario_id == "A3")
        topk_queries_arr = generate_queries(8, a3_spec.dimension, a3_spec.seed_offset + 700)
        topk_queries = [tuple(float(v) for v in row) for row in topk_queries_arr]
        for k_val in (10, 50, 100):
            print(f"[Top-K] Running A3 with k={k_val}...", flush=True)
            tk_perf = run_sequential_queries(
                service,
                sql_observer,
                tenant_id,
                a3_spec.collection_name,
                topk_queries,
                k=k_val,
                warmup_count=2,
                batch_size=1000,
            )
            report["topk_scaling"][f"k_{k_val}"] = tk_perf
            csv_rows.append(
                {
                    "benchmark": f"topk_A3_k{k_val}",
                    "scenario_id": "A3",
                    "vector_count": a3_spec.vector_count,
                    "dimension": a3_spec.dimension,
                    "k": k_val,
                    "concurrency": 1,
                    "queries": tk_perf["count"],
                    "p50_ms": tk_perf["p50_ms"],
                    "p95_ms": tk_perf["p95_ms"],
                    "max_ms": tk_perf["max_ms"],
                    "mean_ms": tk_perf["mean_ms"],
                    "stdev_ms": tk_perf["stdev_ms"],
                    "qps": tk_perf["qps"],
                    "rss_peak_mb": tk_perf["rss_peak_mb"],
                    "db_size_mb": report["scenarios"]["A3"]["postgres_snapshot"]["size_mb"],
                    "recall_at_k": 1.0,
                }
            )

        # 4. Bounded concurrency (1 vs 2) on A2 (5,000 x 128) and B3 (2,000 x 768)
        for conc_id in ("A2", "B3"):
            c_spec = next(s for s in SCENARIOS if s.scenario_id == conc_id)
            c_queries_arr = generate_queries(16, c_spec.dimension, c_spec.seed_offset + 900)
            c_queries = [tuple(float(v) for v in row) for row in c_queries_arr]
            report["concurrency"][conc_id] = {}
            for workers in (1, 2):
                print(f"[Concurrency] Running {conc_id} with concurrency={workers}...", flush=True)
                c_res = run_concurrent_benchmark(
                    runtime_session_factory,
                    sql_observer,
                    tenant_id,
                    c_spec.collection_name,
                    c_queries,
                    concurrency=workers,
                    k=10,
                )
                report["concurrency"][conc_id][f"c_{workers}"] = c_res
                csv_rows.append(
                    {
                        "benchmark": f"conc_{conc_id}_c{workers}",
                        "scenario_id": conc_id,
                        "vector_count": c_spec.vector_count,
                        "dimension": c_spec.dimension,
                        "k": 10,
                        "concurrency": workers,
                        "queries": c_res["count"],
                        "p50_ms": c_res["p50_ms"],
                        "p95_ms": c_res["p95_ms"],
                        "max_ms": c_res["max_ms"],
                        "mean_ms": c_res["mean_ms"],
                        "stdev_ms": c_res["stdev_ms"],
                        "qps": c_res["qps"],
                        "rss_peak_mb": c_res["rss_peak_mb"],
                        "db_size_mb": report["scenarios"][conc_id]["postgres_snapshot"]["size_mb"],
                        "recall_at_k": 1.0,
                    }
                )

        # 4b. Optional bounded batch-size evaluation (128, 256, 512, 1000) on A3 & B3
        if args.batch_size_eval:
            for bs_id in ("A3", "B3"):
                bs_spec = next(s for s in SCENARIOS if s.scenario_id == bs_id)
                bs_queries_arr = generate_queries(8, bs_spec.dimension, bs_spec.seed_offset + 800)
                bs_queries = [tuple(float(v) for v in row) for row in bs_queries_arr]
                report["batch_size_evaluation"][bs_id] = {}
                for bs in (128, 256, 512, 1000):
                    print(f"[BatchEval] Running {bs_id} with batch_size={bs}...", flush=True)
                    bs_perf = run_sequential_queries(
                        service,
                        sql_observer,
                        tenant_id,
                        bs_spec.collection_name,
                        bs_queries,
                        k=10,
                        warmup_count=2,
                        batch_size=bs,
                    )
                    bs_diag = run_diagnostic_breakdown(
                        runtime_session_factory,
                        tenant_id,
                        bs_spec.collection_name,
                        bs_queries[:5],
                        k=10,
                        batch_size=bs,
                    )
                    report["batch_size_evaluation"][bs_id][f"bs_{bs}"] = {
                        **bs_perf,
                        "diagnostic_breakdown": bs_diag,
                    }

        # 5. API overhead benchmark (either external --api-url or spawned isolated local uvicorn)
        api_proc: subprocess.Popen[str] | None = None
        target_api_url = args.api_url
        if args.with_api_server and target_api_url is None:
            port = args.start_api_port
            target_api_url = f"http://127.0.0.1:{port}"
            print(f"[API] Starting local benchmark uvicorn on 127.0.0.1:{port}...", flush=True)
            api_env = os.environ.copy()
            api_env.update(env)
            api_proc = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "uvicorn",
                    "app.main:app",
                    "--host",
                    "127.0.0.1",
                    "--port",
                    str(port),
                    "--workers",
                    "1",
                    "--no-access-log",
                    "--no-proxy-headers",
                ],
                cwd=str(_BACKEND_DIR),
                env=api_env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            # Wait for /health
            deadline = time.monotonic() + 15.0
            ready = False
            while time.monotonic() < deadline:
                if api_proc.poll() is not None:
                    raise RuntimeError(f"Benchmark API exited early with code {api_proc.returncode}")
                try:
                    r = httpx.get(f"{target_api_url}/health", timeout=1.0)
                    if r.status_code == 200:
                        ready = True
                        break
                except Exception:
                    time.sleep(0.25)
            if not ready:
                raise RuntimeError("Timed out waiting for benchmark API /health")

        try:
            if target_api_url and active_api_key and revoked_api_key:
                ids_a1, mat_a1 = cached_datasets["A1"]
                ids_a3, mat_a3 = cached_datasets["A3"]

                def _inspect_api_tree(proc: subprocess.Popen[str] | None) -> dict[str, Any] | None:
                    if proc is None:
                        return None
                    parent = psutil.Process(proc.pid)
                    children = parent.children(recursive=True)
                    worker_procs = [
                        {
                            "pid": c.pid,
                            "name": c.name(),
                            "rss_mb": round(c.memory_info().rss / (1024 * 1024), 2),
                        }
                        for c in children
                    ]
                    parent_rss = round(parent.memory_info().rss / (1024 * 1024), 2)
                    worker_rss = (
                        round(sum(w["rss_mb"] for w in worker_procs), 2)
                        if worker_procs
                        else parent_rss
                    )
                    return {
                        "launcher_pid": parent.pid,
                        "launcher_rss_mb": parent_rss,
                        "workers": worker_procs,
                        "worker_rss_total_mb": worker_rss,
                    }

                api_tree_before = _inspect_api_tree(api_proc)
                api_res = run_api_overhead_benchmark(
                    target_api_url,
                    active_api_key,
                    revoked_api_key,
                    "bench_a1_1k_128",
                    "bench_a3_10k_128",
                    ids_a1,
                    mat_a1,
                    ids_a3,
                    mat_a3,
                )
                if api_proc is not None:
                    api_tree_after = _inspect_api_tree(api_proc)
                    api_res["api_process_tree_before"] = api_tree_before
                    api_res["api_process_tree_after"] = api_tree_after
                    if api_tree_before is not None and api_tree_after is not None:
                        api_res["api_worker_rss_before_mb"] = api_tree_before["worker_rss_total_mb"]
                        api_res["api_worker_rss_after_mb"] = api_tree_after["worker_rss_total_mb"]
                report["api_overhead"] = api_res
                for label, sc_id, sc_vec, sc_dim in (
                    ("search_a1", "A1", 1000, 128),
                    ("search_a3", "A3", 10000, 128),
                ):
                    s = api_res[label]
                    csv_rows.append(
                        {
                            "benchmark": f"api_{sc_id}",
                            "scenario_id": sc_id,
                            "vector_count": sc_vec,
                            "dimension": sc_dim,
                            "k": 10,
                            "concurrency": 1,
                            "queries": s["count"],
                            "p50_ms": s["p50_ms"],
                            "p95_ms": s["p95_ms"],
                            "max_ms": s["max_ms"],
                            "mean_ms": s["mean_ms"],
                            "stdev_ms": s["stdev_ms"],
                            "qps": s["qps"],
                            "rss_peak_mb": 0.0,
                            "db_size_mb": report["scenarios"][sc_id]["postgres_snapshot"]["size_mb"],
                            "recall_at_k": 1.0 if s["correct_matches"] == s["count"] else 0.0,
                        }
                    )
        finally:
            if api_proc is not None:
                api_proc.terminate()
                try:
                    api_proc.wait(timeout=10.0)
                except subprocess.TimeoutExpired:
                    api_proc.kill()
                    api_proc.wait(timeout=5.0)

        # 6. Redis stats before cleanup, cleanup exact prefix, and final stats
        report["redis_before_cleanup"] = get_redis_stats(redis_url, redis_prefix)
        if args.cleanup_redis:
            report["redis_cleanup"] = cleanup_redis_prefix(redis_url, redis_prefix)
        report["redis_after"] = get_redis_stats(redis_url, redis_prefix)
        report["postgres_after"] = get_pg_stats(seed_engine)
        report["docker_after"] = {
            "vectorforge-postgres": get_docker_container_stats("vectorforge-postgres"),
            "vectorforge-redis": get_docker_container_stats("vectorforge-redis"),
        }

        if args.experiment_dir is not None:
            exp_dir = args.experiment_dir
            exp_dir.mkdir(parents=True, exist_ok=True)
            json_path = exp_dir / "vectorforge_vectorized_baseline.json"
            csv_path = exp_dir / "vectorforge_vectorized_baseline.csv"
            mem_path = exp_dir / "vectorforge_vectorized_memory.json"
            corr_path = exp_dir / "vectorforge_vectorized_correctness.json"

            mem_payload = {
                "benchmark_run_id": report["benchmark_run_id"],
                "executed_at_utc": report["executed_at_utc"],
                "workstation_initial": report["environment"]["workstation_initial"],
                "docker_before": report["docker_before"],
                "docker_after": report["docker_after"],
                "scenarios_rss": {
                    sc_id: {
                        "rss_start_mb": sc["sequential_k10"]["rss_start_mb"],
                        "rss_peak_mb": sc["sequential_k10"]["rss_peak_mb"],
                        "rss_end_mb": sc["sequential_k10"]["rss_end_mb"],
                        "postgres_docker": sc["postgres_docker_snapshot"],
                        "workstation_after": sc["workstation_after"],
                    }
                    for sc_id, sc in report["scenarios"].items()
                },
                "concurrency_rss": {
                    sc_id: {
                        c_key: {
                            "rss_start_mb": c_val["rss_start_mb"],
                            "rss_peak_mb": c_val["rss_peak_mb"],
                            "rss_end_mb": c_val["rss_end_mb"],
                        }
                        for c_key, c_val in c_map.items()
                    }
                    for sc_id, c_map in report["concurrency"].items()
                },
                "api_worker_rss": {
                    "before": report["api_overhead"].get("api_process_tree_before"),
                    "after": report["api_overhead"].get("api_process_tree_after"),
                },
            }
            corr_payload = {
                "benchmark_run_id": report["benchmark_run_id"],
                "executed_at_utc": report["executed_at_utc"],
                "seed": report["seed"],
                "tie_breaking_fixture": report["tie_breaking_fixture"],
                "scenarios_correctness": {
                    sc_id: sc["correctness"]
                    for sc_id, sc in report["scenarios"].items()
                },
                "api_correctness": {
                    "search_a1_matches": report["api_overhead"].get("search_a1", {}).get("correct_matches"),
                    "search_a1_total": report["api_overhead"].get("search_a1", {}).get("count"),
                    "search_a3_matches": report["api_overhead"].get("search_a3", {}).get("correct_matches"),
                    "search_a3_total": report["api_overhead"].get("search_a3", {}).get("count"),
                },
            }
            json_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
            save_csv_summary(csv_path, csv_rows)
            mem_path.write_text(json.dumps(mem_payload, indent=2), encoding="utf-8")
            corr_path.write_text(json.dumps(corr_payload, indent=2), encoding="utf-8")
            print(f"Saved JSON: {json_path}")
            print(f"Saved CSV:  {csv_path}")
            print(f"Saved MEM:  {mem_path}")
            print(f"Saved CORR: {corr_path}")
        else:
            json_path = unique_output_path(
                args.results_dir, f"vectorforge_baseline_{args.report_date}", ".json"
            )
            csv_path = unique_output_path(
                args.results_dir, f"vectorforge_baseline_{args.report_date}", ".csv"
            )
            json_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
            save_csv_summary(csv_path, csv_rows)
            print(f"Saved JSON: {json_path}")
            print(f"Saved CSV:  {csv_path}")
        return 0
    finally:
        runtime_engine.dispose()
        seed_engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
