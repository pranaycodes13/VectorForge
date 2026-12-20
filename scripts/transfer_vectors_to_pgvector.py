"""Bounded read-only transfer of benchmark vectors into pgvector_experiment.

Step 15.6.16B transfer utility:
- Reads source float64 vectors from ``vectorforge_benchmark`` (127.0.0.1:5435)
  using ``vectorforge_benchmark_app`` inside a ``BEGIN READ ONLY`` transaction
  with a bounded server-side cursor (batch size <= 250).
- Converts vectors to IEEE-754 float32 for pgvector ``vector(D)`` storage and
  quantifies exact quantization error + canonical SHA-256 checksums.
- Writes exclusively to ``vectorforge_pgvector_experiment`` (127.0.0.1:5436)
  schema ``pgvector_experiment`` using ``vectorforge_pgvector_admin`` with
  bounded per-batch commits.
- Never prints or stores passwords or full connection strings.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import UTC, datetime
import os
from pathlib import Path
from typing import Any

import numpy as np
import psycopg
from dotenv import dotenv_values

_REPO_ROOT = Path(__file__).resolve().parents[1]
_DEFAULT_ENV_FILE = _REPO_ROOT / ".env.local-benchmark"
_DEFAULT_SECRET_DIR = Path(os.getenv("VECTORFORGE_EXPERIMENT_SECRET_DIR") or (Path.home() / "VectorForgeBackups" / "pgvector-experiment"))
_DEFAULT_MANIFEST_PATH = (
    _REPO_ROOT
    / "benchmarks"
    / "results"
    / "pgvector_exact_2026-12-17"
    / "pgvector_transfer_manifest.json"
)

ALLOWED_DIMS = (16, 128, 384, 768)
TABLE_BY_DIM: dict[int, str] = {
    16: "pgvector_experiment.vectors_16",
    128: "pgvector_experiment.vectors_128",
    384: "pgvector_experiment.vectors_384",
    768: "pgvector_experiment.vectors_768",
}

EXPECTED_COLLECTIONS: tuple[tuple[str, int, int], ...] = (
    ("bench_tie_fixture", 16, 8),
    ("bench_a1_1k_128", 128, 1_000),
    ("bench_a2_5k_128", 128, 5_000),
    ("bench_a3_10k_128", 128, 10_000),
    ("bench_b1_2k_128", 128, 2_000),
    ("bench_b2_2k_384", 384, 2_000),
    ("bench_b3_2k_768", 768, 2_000),
)


def _format_pgvector_literal(vec_f32: np.ndarray) -> str:
    return "[" + ",".join(repr(float(x)) for x in vec_f32) + "]"


def ensure_experiment_tables(admin_conn: psycopg.Connection[Any]) -> None:
    """Create dimension-specific tables in pgvector_experiment if absent."""
    with admin_conn.cursor() as cur:
        cur.execute(
            """
            SELECT table_name
            FROM information_schema.tables
            WHERE table_schema = 'pgvector_experiment'
            """
        )
        existing = {row[0] for row in cur.fetchall()}
        expected_names = {f"vectors_{d}" for d in ALLOWED_DIMS}
        if existing and existing != expected_names:
            raise RuntimeError(
                f"Unexpected tables in pgvector_experiment: {sorted(existing)}"
            )
        if existing == expected_names:
            for dim in ALLOWED_DIMS:
                tbl = TABLE_BY_DIM[dim]
                cur.execute(f"SELECT count(*) FROM {tbl}")
                cnt = int(cur.fetchone()[0])
                if cnt > 0:
                    raise RuntimeError(
                        f"STOP: Destination table {tbl} already contains {cnt} rows."
                    )
        else:
            for dim in ALLOWED_DIMS:
                tbl = TABLE_BY_DIM[dim]
                cur.execute(
                    f"""
                    CREATE TABLE {tbl} (
                        collection_name TEXT NOT NULL COLLATE "C",
                        vector_id TEXT NOT NULL COLLATE "C",
                        embedding vector({dim}) NOT NULL,
                        PRIMARY KEY (collection_name, vector_id)
                    )
                    """
                )
        # Verify runtime SELECT grant and zero ANN/embedding indexes
        cur.execute(
            """
            SELECT tablename, indexname, indexdef
            FROM pg_indexes
            WHERE schemaname = 'pgvector_experiment'
            ORDER BY tablename, indexname
            """
        )
        indexes = cur.fetchall()
        for _tbl, _idx_name, idx_def in indexes:
            lowered = idx_def.lower()
            if "hnsw" in lowered or "ivfflat" in lowered or "embedding" in lowered:
                raise RuntimeError(f"Safety block: unexpected vector index: {idx_def}")
    admin_conn.commit()


def transfer_all(
    src_dsn: str,
    admin_conninfo: dict[str, Any],
    app_conninfo: dict[str, Any],
    *,
    batch_size: int = 250,
) -> dict[str, Any]:
    if batch_size <= 0 or batch_size > 500:
        raise ValueError("batch_size must be between 1 and 500")

    f32_max = float(np.finfo(np.float32).max)
    dataset_manifests: list[dict[str, Any]] = []
    total_transferred = 0

    with psycopg.connect(**admin_conninfo, autocommit=False) as dst_conn:
        ensure_experiment_tables(dst_conn)

        with psycopg.connect(src_dsn) as src_conn:
            with src_conn.cursor() as s_meta:
                s_meta.execute("BEGIN READ ONLY")
                s_meta.execute(
                    """
                    SELECT c.id, c.name, c.dimension, count(v.id)
                    FROM collections c
                    LEFT JOIN vectors v ON v.collection_id = c.id
                    GROUP BY c.id, c.name, c.dimension
                    """
                )
                src_cols = {
                    name: (col_id, int(dim), int(cnt))
                    for col_id, name, dim, cnt in s_meta.fetchall()
                }
                s_meta.execute("COMMIT")

            for col_name, expected_dim, expected_count in EXPECTED_COLLECTIONS:
                if col_name not in src_cols:
                    raise RuntimeError(f"Missing source collection: {col_name}")
                col_id, actual_dim, actual_count = src_cols[col_name]
                if actual_dim != expected_dim or actual_count != expected_count:
                    raise RuntimeError(
                        f"Source mismatch for {col_name}: dim={actual_dim}/{expected_dim}, "
                        f"count={actual_count}/{expected_count}"
                    )

                tbl = TABLE_BY_DIM[expected_dim]
                insert_sql = (
                    f"INSERT INTO {tbl} (collection_name, vector_id, embedding) "
                    f"VALUES (%s, %s, %s::vector({expected_dim}))"
                )

                src_hash = hashlib.sha256()
                dst_hash = hashlib.sha256()
                converted_count = 0
                rejected_count = 0
                min_abs_err: float | None = None
                max_abs_err = 0.0
                sum_abs_err = 0.0
                elem_count = 0
                max_rel_err = 0.0
                batches_committed = 0

                with src_conn.transaction():
                    with src_conn.cursor() as rcur:
                        rcur.execute("SET TRANSACTION READ ONLY")
                    with src_conn.cursor(name=f"stream_{col_name}") as stream_cur:
                        stream_cur.itersize = batch_size
                        stream_cur.execute(
                            """
                            SELECT vector_id, values
                            FROM vectors
                            WHERE collection_id = %s
                            ORDER BY vector_id COLLATE "C" ASC
                            """,
                            (col_id,),
                        )
                        while True:
                            rows = stream_cur.fetchmany(batch_size)
                            if not rows:
                                break

                            payload: list[tuple[str, str, str]] = []
                            for vid, raw_vals in rows:
                                if not isinstance(vid, str) or not vid.strip():
                                    rejected_count += 1
                                    raise RuntimeError(f"Invalid vector_id in {col_name}")
                                if len(raw_vals) != expected_dim:
                                    rejected_count += 1
                                    raise RuntimeError(
                                        f"Dimension mismatch in {col_name}: {len(raw_vals)} != {expected_dim}"
                                    )
                                arr64 = np.asarray(raw_vals, dtype=np.float64)
                                if not bool(np.all(np.isfinite(arr64))):
                                    rejected_count += 1
                                    raise RuntimeError(f"Non-finite value in {col_name}/{vid}")
                                if bool(np.any(np.abs(arr64) > f32_max)):
                                    rejected_count += 1
                                    raise RuntimeError(
                                        f"Value exceeds float32 range in {col_name}/{vid}"
                                    )

                                arr32 = arr64.astype(np.float32)
                                if not bool(np.all(np.isfinite(arr32))):
                                    rejected_count += 1
                                    raise RuntimeError(f"Float32 conversion non-finite in {col_name}/{vid}")

                                abs_err = np.abs(arr64 - arr32.astype(np.float64))
                                batch_min = float(np.min(abs_err))
                                batch_max = float(np.max(abs_err))
                                min_abs_err = (
                                    batch_min
                                    if min_abs_err is None
                                    else min(min_abs_err, batch_min)
                                )
                                max_abs_err = max(max_abs_err, batch_max)
                                sum_abs_err += float(np.sum(abs_err))
                                elem_count += expected_dim

                                nonzero_mask = np.abs(arr64) > 1e-12
                                if bool(np.any(nonzero_mask)):
                                    rel = float(
                                        np.max(
                                            abs_err[nonzero_mask] / np.abs(arr64[nonzero_mask])
                                        )
                                    )
                                    max_rel_err = max(max_rel_err, rel)

                                vid_bytes = vid.encode("utf-8") + b"\x00"
                                src_hash.update(vid_bytes)
                                src_hash.update(arr64.astype("<f8", copy=False).tobytes())
                                dst_hash.update(vid_bytes)
                                dst_hash.update(arr32.astype("<f4", copy=False).tobytes())

                                payload.append((col_name, vid, _format_pgvector_literal(arr32)))
                                converted_count += 1

                            with dst_conn.cursor() as wcur:
                                wcur.executemany(insert_sql, payload)
                            dst_conn.commit()
                            batches_committed += 1

                # Verify destination count & finiteness
                with dst_conn.cursor() as vcur:
                    vcur.execute(
                        f"SELECT count(*), count(DISTINCT vector_id) FROM {tbl} WHERE collection_name = %s",
                        (col_name,),
                    )
                    dst_count, dst_distinct = vcur.fetchone()
                    if int(dst_count) != expected_count or int(dst_distinct) != expected_count:
                        raise RuntimeError(
                            f"Verification failed for {col_name}: count={dst_count}, distinct={dst_distinct}"
                        )
                    vcur.execute(
                        f"""
                        SELECT count(*) FROM {tbl}
                        WHERE collection_name = %s AND vector_dims(embedding) <> %s
                        """,
                        (col_name, expected_dim),
                    )
                    bad_dims = int(vcur.fetchone()[0])
                    if bad_dims != 0:
                        raise RuntimeError(f"Bad destination dimensions in {col_name}: {bad_dims}")

                total_transferred += int(dst_count)
                dataset_manifests.append(
                    {
                        "collection_name": col_name,
                        "target_table": tbl,
                        "dimension": expected_dim,
                        "source_count": actual_count,
                        "destination_count": int(dst_count),
                        "converted_vectors": converted_count,
                        "rejected_vectors": rejected_count,
                        "batches_committed": batches_committed,
                        "batch_size": batch_size,
                        "min_abs_float32_error": min_abs_err or 0.0,
                        "max_abs_float32_error": max_abs_err,
                        "mean_abs_float32_error": sum_abs_err / elem_count if elem_count else 0.0,
                        "max_relative_float32_error": max_rel_err,
                        "source_float64_sha256": src_hash.hexdigest(),
                        "destination_float32_sha256": dst_hash.hexdigest(),
                    }
                )
                print(
                    f"[Transfer] {col_name}: {dst_count}/{expected_count} rows "
                    f"({batches_committed} batches, max_abs_err={max_abs_err:.3e})",
                    flush=True,
                )

        # Destination DB & index stats
        with dst_conn.cursor() as cur:
            cur.execute("SELECT pg_database_size(current_database()), pg_size_pretty(pg_database_size(current_database()))")
            db_bytes, db_pretty = cur.fetchone()
            cur.execute(
                """
                SELECT tablename, indexname, indexdef
                FROM pg_indexes
                WHERE schemaname = 'pgvector_experiment'
                ORDER BY tablename, indexname
                """
            )
            pg_indexes = [
                {"table": r[0], "index": r[1], "definition": r[2]}
                for r in cur.fetchall()
            ]
            cur.execute(
                """
                SELECT
                    relname,
                    pg_relation_size(oid) AS table_bytes,
                    pg_indexes_size(oid) AS index_bytes,
                    pg_total_relation_size(oid) AS total_bytes
                FROM pg_class
                WHERE relnamespace = 'pgvector_experiment'::regnamespace AND relkind = 'r'
                ORDER BY relname
                """
            )
            table_sizes = [
                {
                    "table": r[0],
                    "table_bytes": int(r[1]),
                    "index_bytes": int(r[2]),
                    "total_bytes": int(r[3]),
                }
                for r in cur.fetchall()
            ]

    # Verify least-privilege runtime role permissions across all 4 tables
    role_checks: dict[str, Any] = {"select_verified": [], "write_denied": []}
    with psycopg.connect(**app_conninfo, autocommit=True) as rconn:
        with rconn.cursor() as rcur:
            for dim in ALLOWED_DIMS:
                tbl = TABLE_BY_DIM[dim]
                rcur.execute(f"SELECT count(*) FROM {tbl}")
                cnt = int(rcur.fetchone()[0])
                role_checks["select_verified"].append({"table": tbl, "count": cnt})

                for op_name, sql_stmt in (
                    ("INSERT", f"INSERT INTO {tbl} (collection_name, vector_id, embedding) VALUES ('x','y','[{','.join(['0']*dim)}]')"),
                    ("UPDATE", f"UPDATE {tbl} SET vector_id = 'z' WHERE false"),
                    ("DELETE", f"DELETE FROM {tbl} WHERE false"),
                ):
                    denied = False
                    try:
                        rcur.execute(sql_stmt)
                    except psycopg.errors.InsufficientPrivilege:
                        denied = True
                    if not denied:
                        raise RuntimeError(f"Runtime role unexpectedly allowed {op_name} on {tbl}!")
                    role_checks["write_denied"].append({"table": tbl, "operation": op_name, "denied": True})

    return {
        "executed_at_utc": datetime.now(UTC).isoformat(),
        "batch_size": batch_size,
        "total_transferred": total_transferred,
        "datasets": dataset_manifests,
        "destination_db_size_bytes": int(db_bytes),
        "destination_db_size_pretty": db_pretty,
        "table_sizes": table_sizes,
        "pg_indexes": pg_indexes,
        "runtime_role_verification": role_checks,
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Bounded transfer of benchmark vectors from vectorforge_benchmark to vectorforge_pgvector_experiment."
    )
    parser.add_argument("--env-file", type=Path, default=_DEFAULT_ENV_FILE)
    parser.add_argument("--secret-dir", type=Path, default=_DEFAULT_SECRET_DIR)
    parser.add_argument("--manifest-path", type=Path, default=_DEFAULT_MANIFEST_PATH)
    parser.add_argument("--batch-size", type=int, default=250)
    args = parser.parse_args()

    src_dsn = dotenv_values(args.env_file)["DATABASE_URL"].replace(
        "postgresql+psycopg://", "postgresql://"
    )
    admin_pw = (args.secret_dir / "postgres_password.txt").read_text(encoding="ascii").strip()
    app_pw = (args.secret_dir / "runtime_password.txt").read_text(encoding="ascii").strip()

    admin_conninfo = {
        "host": "127.0.0.1",
        "port": 5436,
        "dbname": "vectorforge_pgvector_experiment",
        "user": "vectorforge_pgvector_admin",
        "password": admin_pw,
    }
    app_conninfo = {
        "host": "127.0.0.1",
        "port": 5436,
        "dbname": "vectorforge_pgvector_experiment",
        "user": "vectorforge_pgvector_app",
        "password": app_pw,
    }

    manifest = transfer_all(
        src_dsn, admin_conninfo, app_conninfo, batch_size=args.batch_size
    )
    args.manifest_path.parent.mkdir(parents=True, exist_ok=True)
    args.manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print(f"Saved manifest: {args.manifest_path} (total={manifest['total_transferred']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
