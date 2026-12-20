"""Step 15.6.18 (Steps G & H): Float32 representability boundary & pgvector operator matrix.

Tests independently from production validation:
- Boundary Groups A..F (ordinary, float32 normal limits, subnormals, overflow,
  whole-vector collapse, large-distance L2/L1/cosine overflow)
- Complete 13x3 direct pgvector SQL operator matrix (<=> cosine, <-> euclidean,
  <+> manhattan) using the SELECT-only runtime role without creating tables.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from datetime import UTC, datetime
import os
from pathlib import Path
from typing import Any

import numpy as np
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.engine import URL

_REPO_ROOT = Path(__file__).resolve().parents[1]
_BACKEND_DIR = _REPO_ROOT / "backend"
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from app.core.distance import (  # noqa: E402
    cosine_distance as scalar_cosine_distance,
    euclidean_distance as scalar_euclidean_distance,
    manhattan_distance as scalar_manhattan_distance,
)

DEFAULT_SECRET_DIR = Path(os.getenv("VECTORFORGE_EXPERIMENT_SECRET_DIR") or (Path.home() / "VectorForgeBackups" / "pgvector-experiment"))
DEFAULT_OUT_PATH = (
    _REPO_ROOT
    / "benchmarks"
    / "results"
    / "metric_precision_2026-12-17"
    / "float32_boundary_results.json"
)

F32_INFO = np.finfo(np.float32)
FLT_MAX = float(F32_INFO.max)
FLT_MIN_NORMAL = float(F32_INFO.tiny)
FLT_TRUE_MIN = float(np.nextafter(np.float32(0.0), np.float32(1.0)))
FLT_MAX_ULP = float(F32_INFO.max) - float(
    np.nextafter(np.float32(F32_INFO.max), np.float32(0.0))
)


def build_pgv_readonly_engine(secret_dir: Path = DEFAULT_SECRET_DIR) -> Engine:
    pw = (secret_dir / "runtime_password.txt").read_text(encoding="ascii").strip()
    url = URL.create(
        drivername="postgresql+psycopg",
        username="vectorforge_pgvector_app",
        password=pw,
        host="127.0.0.1",
        port=5436,
        database="vectorforge_pgvector_experiment",
    )
    return create_engine(url, pool_size=2, max_overflow=0, pool_pre_ping=True)


def format_pgvector_literal_f64(values: list[float] | np.ndarray) -> str:
    """Format raw Python floats so pgvector parses/casts inputs directly."""
    return "[" + ",".join(repr(float(x)) for x in values) + "]"


def scalar_conversion_metrics(x64: float) -> dict[str, Any]:
    with np.errstate(over="ignore", under="ignore", invalid="ignore"):
        x32 = np.float32(np.float64(x64))
    x32_py = float(x32)
    is_fin = bool(math.isfinite(x32_py))
    abs_err = abs(x32_py - x64) if is_fin else None
    rel_err = (abs_err / abs(x64)) if (is_fin and x64 != 0.0 and abs_err is not None) else (0.0 if x64 == 0.0 and is_fin else None)
    return {
        "float64": x64,
        "float32": x32_py if is_fin else str(x32_py),
        "abs_error": abs_err,
        "rel_error": rel_err,
        "is_finite": is_fin,
        "is_overflow": bool(math.isinf(x32_py)),
        "nonzero_became_zero": bool(x64 != 0.0 and x32_py == 0.0),
        "is_nonzero_subnormal": bool(
            is_fin and x32_py != 0.0 and abs(x32_py) < FLT_MIN_NORMAL
        ),
    }


def _probe_pgvector_cast_single(pgv_engine: Engine, val: float) -> dict[str, Any]:
    lit = "[" + repr(float(val)) + "]"
    with pgv_engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        try:
            row = conn.execute(
                text("SELECT CAST(:v AS vector(1))::text"),
                {"v": lit},
            ).scalar_one()
            return {"accepted": True, "stored_text": str(row), "error": None}
        except Exception as exc:
            return {"accepted": False, "stored_text": None, "error": f"{type(exc).__name__}"}


def _probe_pgvector_pair(
    pgv_engine: Engine,
    metric: str,
    vec_a: list[float] | np.ndarray,
    vec_b: list[float] | np.ndarray,
) -> dict[str, Any]:
    op_map = {"cosine": "<=>", "euclidean": "<->", "manhattan": "<+>"}
    scalar_map = {
        "cosine": scalar_cosine_distance,
        "euclidean": scalar_euclidean_distance,
        "manhattan": scalar_manhattan_distance,
    }
    op = op_map[metric]
    dim = len(vec_a)
    lit_a = format_pgvector_literal_f64(vec_a)
    lit_b = format_pgvector_literal_f64(vec_b)

    vf_res: dict[str, Any]
    try:
        d64 = scalar_map[metric]([float(x) for x in vec_a], [float(x) for x in vec_b])
        vf_res = {
            "success": True,
            "distance": float(d64) if math.isfinite(d64) else str(d64),
            "is_finite": math.isfinite(d64),
            "error": None,
        }
    except Exception as exc:
        vf_res = {
            "success": False,
            "distance": None,
            "is_finite": False,
            "error": f"{type(exc).__name__}: {exc}",
        }

    pgv_res: dict[str, Any]
    with pgv_engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        try:
            val = conn.execute(
                text(f"SELECT CAST(:a AS vector({dim})) {op} CAST(:b AS vector({dim}))"),
                {"a": lit_a, "b": lit_b},
            ).scalar_one()
            d_pg = float(val)
            pgv_res = {
                "success": True,
                "distance": d_pg if math.isfinite(d_pg) else str(d_pg),
                "is_finite": math.isfinite(d_pg),
                "is_nan": math.isnan(d_pg),
                "is_inf": math.isinf(d_pg),
                "error": None,
            }
        except Exception as exc:
            pgv_res = {
                "success": False,
                "distance": None,
                "is_finite": False,
                "is_nan": False,
                "is_inf": False,
                "error": type(exc).__name__,
            }

    return {"vectorforge_float64": vf_res, "pgvector": pgv_res}


def run_boundary_suite(pgv_engine: Engine) -> dict[str, Any]:
    # Group A: Ordinary values
    group_a = [
        scalar_conversion_metrics(v)
        for v in (0.0, 1.0, -1.0, 0.1, -0.1, 3.0, 1e-10, 1e-20, 1e-30)
    ]

    # Group B: Normal range limits
    normal_inputs = [
        ("flt_max", FLT_MAX),
        ("flt_max_plus_0.25_ulp", FLT_MAX + 0.25 * FLT_MAX_ULP),
        ("flt_max_plus_0.5_ulp", FLT_MAX + 0.5 * FLT_MAX_ULP),
        ("flt_max_plus_1.0_ulp", FLT_MAX + 1.0 * FLT_MAX_ULP),
        ("neg_flt_max", -FLT_MAX),
        ("neg_flt_max_minus_1.0_ulp", -FLT_MAX - 1.0 * FLT_MAX_ULP),
        ("flt_min_normal", FLT_MIN_NORMAL),
        ("nextafter_flt_min_normal_up", float(math.nextafter(FLT_MIN_NORMAL, math.inf))),
        ("nextafter_flt_min_normal_down", float(math.nextafter(FLT_MIN_NORMAL, 0.0))),
        ("neg_flt_min_normal", -FLT_MIN_NORMAL),
    ]
    group_b = []
    for label, val in normal_inputs:
        m = scalar_conversion_metrics(val)
        m["label"] = label
        m["pgvector_cast"] = _probe_pgvector_cast_single(pgv_engine, val)
        group_b.append(m)

    # Group C: Subnormal range
    subnormal_inputs = [
        ("flt_true_min", FLT_TRUE_MIN),
        ("flt_true_min_x2", FLT_TRUE_MIN * 2.0),
        ("flt_true_min_x100", FLT_TRUE_MIN * 100.0),
        ("flt_min_normal_half", FLT_MIN_NORMAL * 0.5),
        ("halfway_0.5_true_min_even", FLT_TRUE_MIN * 0.5),
        ("above_half_0.51_true_min", FLT_TRUE_MIN * 0.51),
        ("below_half_0.49_true_min", FLT_TRUE_MIN * 0.49),
        ("halfway_1.5_true_min_even", FLT_TRUE_MIN * 1.5),
        ("neg_flt_true_min", -FLT_TRUE_MIN),
        ("neg_halfway_0.5_true_min_even", -FLT_TRUE_MIN * 0.5),
        ("neg_above_half_0.51_true_min", -FLT_TRUE_MIN * 0.51),
    ]
    group_c = []
    for label, val in subnormal_inputs:
        m = scalar_conversion_metrics(val)
        m["label"] = label
        m["pgvector_cast"] = _probe_pgvector_cast_single(pgv_engine, val)
        group_c.append(m)

    # Group D: Overflow thresholds
    overflow_inputs = [
        ("flt_max", FLT_MAX),
        ("flt_max_x1.0001", FLT_MAX * 1.0001),
        ("1e39", 1e39),
        ("1e200", 1e200),
        ("neg_flt_max_x1.0001", -FLT_MAX * 1.0001),
        ("neg_1e200", -1e200),
    ]
    group_d = []
    for label, val in overflow_inputs:
        m = scalar_conversion_metrics(val)
        m["label"] = label
        m["pgvector_cast"] = _probe_pgvector_cast_single(pgv_engine, val)
        group_d.append(m)

    # Group E: Whole-vector collapse & precision-sensitive rank flip
    collapse_cases = {
        "all_underflow_collapse": {
            "vector": [1e-50, -1e-60, 1e-200],
            "float32": [float(x) for x in np.asarray([1e-50, -1e-60, 1e-200], dtype=np.float32)],
            "cosine_against_unit": _probe_pgvector_pair(
                pgv_engine, "cosine", [1e-50, -1e-60, 1e-200], [1.0, 0.0, 0.0]
            ),
            "euclidean_against_unit": _probe_pgvector_pair(
                pgv_engine, "euclidean", [1e-50, -1e-60, 1e-200], [1.0, 0.0, 0.0]
            ),
        },
        "partial_underflow": {
            "vector": [1.0, 1e-60, 1e-200],
            "float32": [float(x) for x in np.asarray([1.0, 1e-60, 1e-200], dtype=np.float32)],
            "cosine_against_shifted": _probe_pgvector_pair(
                pgv_engine, "cosine", [1.0, 1e-60, 1e-200], [1.0, 1e-60, 0.0]
            ),
        },
        "partial_overflow": {
            "vector": [1.0, 1e39, 0.0],
            "cosine_against_unit": _probe_pgvector_pair(
                pgv_engine, "cosine", [1.0, 1e39, 0.0], [1.0, 0.0, 0.0]
            ),
        },
        "near_tie_rank_inversion_fixture": _run_rank_inversion_fixture(pgv_engine),
    }

    # Group F: Large-distance overflow with individually finite float32 elements
    vec_128_pos = [2e38] * 128
    vec_128_neg = [-2e38] * 128
    vec_128_med_pos = [1e20] * 128
    vec_128_med_neg = [-1e20] * 128
    group_f = {
        "flt_max_1d_opposite": {
            m: _probe_pgvector_pair(pgv_engine, m, [FLT_MAX, 0.0], [-FLT_MAX, 0.0])
            for m in ("cosine", "euclidean", "manhattan")
        },
        "2e38_128d_opposite": {
            m: _probe_pgvector_pair(pgv_engine, m, vec_128_pos, vec_128_neg)
            for m in ("cosine", "euclidean", "manhattan")
        },
        "1e20_128d_opposite": {
            m: _probe_pgvector_pair(pgv_engine, m, vec_128_med_pos, vec_128_med_neg)
            for m in ("cosine", "euclidean", "manhattan")
        },
        "1e19_128d_opposite": {
            m: _probe_pgvector_pair(pgv_engine, m, [1e19] * 128, [-1e19] * 128)
            for m in ("cosine", "euclidean", "manhattan")
        },
    }

    # Step H: 13x3 Direct pgvector numerical operator matrix
    op_matrix = _run_13x3_operator_matrix(pgv_engine)

    return {
        "executed_at_utc": datetime.now(UTC).isoformat(),
        "float32_limits": {
            "max": FLT_MAX,
            "min_normal": FLT_MIN_NORMAL,
            "true_min_subnormal": FLT_TRUE_MIN,
            "eps": float(F32_INFO.eps),
            "max_ulp": FLT_MAX_ULP,
        },
        "group_a_ordinary": group_a,
        "group_b_normal_range": group_b,
        "group_c_subnormal_range": group_c,
        "group_d_overflow": group_d,
        "group_e_collapse_and_rank_inversion": collapse_cases,
        "group_f_large_distance_overflow": group_f,
        "step_h_operator_matrix_13x3": op_matrix,
    }


def _run_rank_inversion_fixture(pgv_engine: Engine) -> dict[str, Any]:
    """Verify read-only CTE ranking where float64 and float32 disagree on tie/order."""
    # Query = [1.0, 0.0, 0.0]
    # vec_z has true Euclidean distance 1e-8 (closer in float64)
    # vec_a has true Euclidean distance 2e-8 (farther in float64, earlier ID)
    # Against [1.0, 0.0, 0.0], wait: [1.0, 1e-8] -> 1e-8 IS representable in float32 cleanly!
    # Instead modify coordinate 0 slightly: 1.0 + 1e-9 collapses to 1.0 in float32!
    # Query = [1.0, 0.0]
    # vec_z = [1.0 + 1e-9, 0.0] -> true L2 = 1e-9, float32 L2 = 0.0
    # vec_a = [1.0 + 2e-9, 0.0] -> true L2 = 2e-9, float32 L2 = 0.0 -> ties -> 'vec_a' < 'vec_z'!
    # Wait: make vec_z closer in float64 ([1.0, 2e-9]) and vec_a ([1.0 + 3e-9, 0.0])?
    # Actually: [1.0, 1e-9] preserves y=1e-9 in float32! We want both differences in x around 1.0 so float32 collapses both to 0.0!
    query = [1.0, 0.0]
    candidates = [
        ("cand_z_closer_f64", [1.0 + 1e-9, 0.0]),
        ("cand_a_farther_f64", [1.0 + 3e-9, 0.0]),
    ]
    f64_ranked = sorted(
        (
            (scalar_euclidean_distance(query, vec), vid)
            for vid, vec in candidates
        ),
        key=lambda x: (x[0], x[1]),
    )
    with pgv_engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        rows = conn.execute(
            text(
                """
                WITH cands(vector_id, embedding) AS (
                    VALUES
                        ('cand_z_closer_f64', CAST(:v1 AS vector(2))),
                        ('cand_a_farther_f64', CAST(:v2 AS vector(2)))
                )
                SELECT vector_id, (embedding <-> CAST(:q AS vector(2))) AS distance
                FROM cands
                ORDER BY distance ASC, vector_id COLLATE "C" ASC
                """
            ),
            {
                "v1": format_pgvector_literal_f64(candidates[0][1]),
                "v2": format_pgvector_literal_f64(candidates[1][1]),
                "q": format_pgvector_literal_f64(query),
            },
        ).all()
    pgv_ranked = [(float(r[1]), str(r[0])) for r in rows]
    return {
        "float64_order": [x[1] for x in f64_ranked],
        "float64_distances": [x[0] for x in f64_ranked],
        "pgvector_float32_order": [x[1] for x in pgv_ranked],
        "pgvector_float32_distances": [x[0] for x in pgv_ranked],
        "rank_inverted_due_to_float32_quantization": [x[1] for x in f64_ranked]
        != [x[1] for x in pgv_ranked],
    }


def _run_13x3_operator_matrix(pgv_engine: Engine) -> dict[str, Any]:
    cases: list[tuple[str, list[float], list[float]]] = [
        ("identical_vectors", [1.0, 2.0, 3.0], [1.0, 2.0, 3.0]),
        ("orthogonal_vectors", [1.0, 0.0, 0.0], [0.0, 1.0, 0.0]),
        ("opposite_vectors", [1.0, 0.0, 0.0], [-1.0, 0.0, 0.0]),
        ("zero_query", [0.0, 0.0, 0.0], [1.0, 2.0, 3.0]),
        ("zero_candidate", [1.0, 2.0, 3.0], [0.0, 0.0, 0.0]),
        ("small_normal_values", [1e-20, 2e-20, 0.0], [1e-20, 0.0, 0.0]),
        (
            "subnormal_values",
            [FLT_TRUE_MIN * 4.0, 0.0, 0.0],
            [FLT_TRUE_MIN * 8.0, 0.0, 0.0],
        ),
        ("underflow_to_zero", [1e-50, 0.0, 0.0], [1.0, 0.0, 0.0]),
        ("max_finite_float32", [FLT_MAX, 0.0, 0.0], [FLT_MAX, 0.0, 0.0]),
        ("overflow_conversion", [1e39, 0.0, 0.0], [1.0, 0.0, 0.0]),
        ("high_dim_large_values", [1e38] * 128, [-1e38] * 128),
        ("close_distances", [1.0, 1e-6, 0.0], [1.0, 0.0, 0.0]),
    ]
    matrix: dict[str, Any] = {}
    for name, vec_a, vec_b in cases:
        matrix[name] = {
            metric: _probe_pgvector_pair(pgv_engine, metric, vec_a, vec_b)
            for metric in ("cosine", "euclidean", "manhattan")
        }

    # 13th fixture: Equal distance ties via read-only VALUES CTE across all 3 metrics
    tie_res: dict[str, Any] = {}
    q = [1.0, 0.0, 0.0]
    tie_cands = [
        ("tie_id_03", [0.0, 2.0, 0.0]),
        ("tie_id_01", [0.0, 0.0, 2.0]),
        ("tie_id_02", [0.0, -2.0, 0.0]),
    ]
    for metric, op, fn in (
        ("cosine", "<=>", scalar_cosine_distance),
        ("euclidean", "<->", scalar_euclidean_distance),
        ("manhattan", "<+>", scalar_manhattan_distance),
    ):
        expected = sorted(
            ((fn(q, v), vid) for vid, v in tie_cands),
            key=lambda x: (x[0], x[1]),
        )
        with pgv_engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            rows = conn.execute(
                text(
                    f"""
                    WITH cands(vector_id, embedding) AS (
                        VALUES
                            ('tie_id_03', CAST(:v1 AS vector(3))),
                            ('tie_id_01', CAST(:v2 AS vector(3))),
                            ('tie_id_02', CAST(:v3 AS vector(3)))
                    )
                    SELECT vector_id, (embedding {op} CAST(:q AS vector(3))) AS distance
                    FROM cands
                    ORDER BY distance ASC, vector_id COLLATE "C" ASC
                    """
                ),
                {
                    "v1": format_pgvector_literal_f64(tie_cands[0][1]),
                    "v2": format_pgvector_literal_f64(tie_cands[1][1]),
                    "v3": format_pgvector_literal_f64(tie_cands[2][1]),
                    "q": format_pgvector_literal_f64(q),
                },
            ).all()
        got_ids = [str(r[0]) for r in rows]
        exp_ids = [x[1] for x in expected]
        tie_res[metric] = {
            "expected_order": exp_ids,
            "pgvector_order": got_ids,
            "match": got_ids == exp_ids,
            "distances": [float(r[1]) for r in rows],
        }
    matrix["equal_distance_ties"] = tie_res
    return matrix


def main() -> int:
    parser = argparse.ArgumentParser(description="Float32 boundary & pgvector 13x3 metric probe.")
    parser.add_argument("--secret-dir", type=Path, default=DEFAULT_SECRET_DIR)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT_PATH)
    args = parser.parse_args()

    args.out.parent.mkdir(parents=True, exist_ok=True)
    engine = build_pgv_readonly_engine(args.secret_dir)
    try:
        report = run_boundary_suite(engine)
    finally:
        engine.dispose()

    args.out.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"Wrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
