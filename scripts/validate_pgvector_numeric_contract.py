"""Step 15.6.18.1: Empirical validation of VectorForge Float32 Numeric Contract against pgvector 1.0.0.

Tests ONLY in rollback-only read transactions against the disposable
vectorforge_pgvector_experiment database (no persistent writes, no production changes):
- Dimension-aware upper bound M_D = 0.25 * sqrt(FLT_MAX / D) across D=1..16000
- Cosine lower norm guard: max(|x_f32|) >= sqrt(FLT_MIN)
- Strict component underflow, subnormal round-to-nearest-even (NumPy vs PostgreSQL strtof)
- Float32 overflow & whole-vector collapse
- Euclidean and Manhattan near-zero distance ties & rank inversion
- Maximum dimension (16000 accepted, 16001 rejected)
"""

from __future__ import annotations

import argparse
import csv
import json
import math
from datetime import UTC, datetime
import os
from pathlib import Path
from typing import Any

import numpy as np
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.engine import URL
from sqlalchemy.exc import SQLAlchemyError

_REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SECRET_DIR = Path(os.getenv("VECTORFORGE_EXPERIMENT_SECRET_DIR") or (Path.home() / "VectorForgeBackups" / "pgvector-experiment"))
DEFAULT_OUT_DIR = _REPO_ROOT / "benchmarks" / "results" / "float32_contract_2026-12-17"

F32_INFO = np.finfo(np.float32)
FLT_MAX = float(F32_INFO.max)
FLT_MIN = float(F32_INFO.tiny)
FLT_TRUE_MIN = float(np.nextafter(np.float32(0.0), np.float32(1.0)))
COSINE_LOWER_BOUND = math.sqrt(FLT_MIN)
COSINE_LOWER_BOUND_F32 = float(np.float32(COSINE_LOWER_BOUND))
MAX_DIM = 16000

UPPER_BOUND_DIMS = (1, 16, 128, 384, 768, 1536, 4096, 8192, 16000)


def build_pgv_engine(secret_dir: Path = DEFAULT_SECRET_DIR) -> Engine:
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


def compute_upper_bound(dim: int) -> dict[str, float]:
    """Derive M_D = 0.25 * sqrt(FLT_MAX / D) in float64 and strict float32 ceiling."""
    m_d_f64 = 0.25 * math.sqrt(FLT_MAX / float(dim))
    m_d_f32_nearest = float(np.float32(m_d_f64))
    # Largest float32 <= m_d_f64 ensures strict theoretical headroom
    if m_d_f32_nearest > m_d_f64:
        m_d_f32_safe = float(np.nextafter(np.float32(m_d_f32_nearest), np.float32(0.0)))
    else:
        m_d_f32_safe = m_d_f32_nearest
    below_f32 = float(np.nextafter(np.float32(m_d_f32_safe), np.float32(0.0)))
    above_f32 = float(np.nextafter(np.float32(m_d_f32_safe), np.float32(np.inf)))
    c_099 = float(np.float32(0.99 * m_d_f32_safe))
    return {
        "dimension": dim,
        "m_d_f64": m_d_f64,
        "m_d_f32_nearest": m_d_f32_nearest,
        "m_d_f32_safe": m_d_f32_safe,
        "c_099": c_099,
        "below_f32": below_f32,
        "above_f32": above_f32,
        "theoretical_max_l2_sq": float(dim) * (2.0 * m_d_f32_safe) ** 2,
        "theoretical_max_cos_norm_sq": float(dim) * (m_d_f32_safe ** 2),
        "theoretical_max_l1": 2.0 * float(dim) * m_d_f32_safe,
    }


def _vec_literal(arr: np.ndarray | list[float]) -> str:
    return "[" + ",".join(repr(float(x)) for x in arr) + "]"


def _uniform_vec_literal(dim: int, val: float) -> str:
    s = repr(float(val))
    return "[" + ",".join([s] * dim) + "]"


def _orthogonal_pair_literals(dim: int, val: float) -> tuple[str, str]:
    s = repr(float(val))
    z = "0.0"
    a = "[" + ",".join([s] + [z] * (dim - 1)) + "]"
    b = "[" + ",".join([z, s] + [z] * (dim - 2)) + "]"
    return a, b


def _exec_rollback_operator(
    engine: Engine,
    sql_expr: str,
    params: dict[str, Any],
    *,
    conn: Any | None = None,
) -> dict[str, Any]:
    if conn is not None:
        trans = conn.begin()
        try:
            row = conn.execute(text(sql_expr), params).one()
            result = [
                float(x) if (isinstance(x, (int, float)) and math.isfinite(float(x))) else str(x)
                for x in row
            ]
            finite = all(
                isinstance(x, (int, float)) and math.isfinite(float(x)) for x in row
            )
            return {"accepted": True, "finite": finite, "values": result, "error": None}
        except SQLAlchemyError as exc:
            return {"accepted": False, "finite": False, "values": None, "error": type(exc).__name__}
        finally:
            trans.rollback()

    with engine.connect() as local_conn:
        return _exec_rollback_operator(engine, sql_expr, params, conn=local_conn)


def _extract_subprobe(comb: dict[str, Any], idxs: list[int]) -> dict[str, Any]:
    vals = comb["values"] if comb["accepted"] and comb["values"] else None
    if not comb["accepted"] or vals is None:
        return {"accepted": False, "finite": False, "values": None, "error": comb["error"]}
    sub_v = [vals[i] for i in idxs]
    return {
        "accepted": True,
        "finite": all(isinstance(x, (int, float)) and math.isfinite(float(x)) for x in sub_v),
        "values": sub_v,
        "error": None,
    }


def validate_dimension_upper_bounds(
    engine: Engine,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    csv_rows: list[dict[str, Any]] = []
    details: dict[str, Any] = {}

    with engine.connect() as conn:
        for dim in UPPER_BOUND_DIMS:
            b = compute_upper_bound(dim)
            dim_detail: dict[str, Any] = {"bounds": b, "probes": {}}

            probe_values = [
                ("0.99_M_D", b["c_099"]),
                ("below_M_D", b["below_f32"]),
                ("M_D", b["m_d_f32_safe"]),
                ("above_M_D", b["above_f32"]),
            ]
            for label, mag in probe_values:
                pos_lit = _uniform_vec_literal(dim, mag)
                neg_lit = _uniform_vec_literal(dim, -mag)

                # Run opposite-sign L2, L2^2, L1, Cosine and same-sign Cosine in one rolled-back query
                comb = _exec_rollback_operator(
                    engine,
                    f"""
                    WITH v AS (
                        SELECT CAST(:a AS vector({dim})) AS a,
                               CAST(:b AS vector({dim})) AS b
                    )
                    SELECT
                        (a <-> b),
                        vector_l2_squared_distance(a, b),
                        (a <+> b),
                        (a <=> a),
                        inner_product(a, a),
                        (a <=> b),
                        inner_product(a, b)
                    FROM v
                    """,
                    {"a": pos_lit, "b": neg_lit},
                    conn=conn,
                )
                l2_opp = _extract_subprobe(comb, [0, 1])
                l1_opp = _extract_subprobe(comb, [2])
                cos_same = _extract_subprobe(comb, [3, 4])
                cos_opp = _extract_subprobe(comb, [5, 6])

                if dim >= 2:
                    oa, ob = _orthogonal_pair_literals(dim, mag)
                    cos_ortho = _exec_rollback_operator(
                        engine,
                        f"SELECT (CAST(:a AS vector({dim})) <=> CAST(:b AS vector({dim})))",
                        {"a": oa, "b": ob},
                        conn=conn,
                    )
                else:
                    cos_ortho = {"accepted": True, "finite": True, "values": [None], "error": None}

                all_finite = (
                    l2_opp["finite"]
                    and l1_opp["finite"]
                    and cos_same["finite"]
                    and cos_opp["finite"]
                    and cos_ortho["finite"]
                )
                dim_detail["probes"][label] = {
                    "magnitude_f32": mag,
                    "l2_opposite": l2_opp,
                    "l1_opposite": l1_opp,
                    "cosine_same": cos_same,
                    "cosine_opposite": cos_opp,
                    "cosine_orthogonal": cos_ortho,
                    "all_operators_finite": all_finite,
                }

                if label == "M_D":
                    csv_rows.append(
                        {
                            "dimension": dim,
                            "m_d_f64": b["m_d_f64"],
                            "m_d_f32_safe": b["m_d_f32_safe"],
                            "l2_opp_dist": l2_opp["values"][0] if l2_opp["values"] else None,
                            "l2_opp_sq_dist": l2_opp["values"][1] if l2_opp["values"] else None,
                            "l1_opp_dist": l1_opp["values"][0] if l1_opp["values"] else None,
                            "cos_same_dist": cos_same["values"][0] if cos_same["values"] else None,
                            "cos_opp_dist": cos_opp["values"][0] if cos_opp["values"] else None,
                            "cos_ortho_dist": cos_ortho["values"][0] if cos_ortho["values"] else None,
                            "all_finite_at_m_d": all_finite,
                            "above_m_d_finite": None,
                        }
                    )
                elif label == "above_M_D" and csv_rows:
                    csv_rows[-1]["above_m_d_finite"] = all_finite

            details[str(dim)] = dim_detail

    return csv_rows, details


def validate_cosine_lower_bound(engine: Engine) -> dict[str, Any]:
    """Verify max(|x_f32|) >= sqrt(FLT_MIN) across subnormals and threshold boundaries."""
    below_thr = float(np.nextafter(np.float32(COSINE_LOWER_BOUND_F32), np.float32(0.0)))
    above_thr = float(np.nextafter(np.float32(COSINE_LOWER_BOUND_F32), np.float32(np.inf)))
    sub_sq_limit = math.sqrt(FLT_TRUE_MIN)

    fixtures: list[tuple[str, list[float], list[float]]] = [
        ("exact_zero", [0.0, 0.0, 0.0], [1.0, 0.0, 0.0]),
        ("far_below_subnormal_45deg_bogus_inf_clamp", [FLT_TRUE_MIN, FLT_TRUE_MIN, 0.0], [1.0, 0.0, 0.0]),
        ("far_below_subnormal_ortho_nan", [FLT_TRUE_MIN, FLT_TRUE_MIN, 0.0], [0.0, 0.0, 1.0]),
        ("multiple_subnormals_16d", [FLT_TRUE_MIN * 100.0] * 16, [1.0] * 16),
        ("near_subnormal_norm_sq_root", [sub_sq_limit * 0.5, 0.0, 0.0], [1.0, 0.0, 0.0]),
        ("just_below_threshold", [below_thr, 0.0, 0.0], [1.0, 0.0, 0.0]),
        ("neg_just_below_threshold", [-below_thr, 0.0, 0.0], [1.0, 0.0, 0.0]),
        ("at_threshold", [COSINE_LOWER_BOUND_F32, 0.0, 0.0], [1.0, 0.0, 0.0]),
        ("neg_at_threshold", [-COSINE_LOWER_BOUND_F32, 0.0, 0.0], [1.0, 0.0, 0.0]),
        ("above_threshold", [above_thr, 0.0, 0.0], [1.0, 0.0, 0.0]),
        ("self_at_threshold", [COSINE_LOWER_BOUND_F32, 0.0, 0.0], [COSINE_LOWER_BOUND_F32, 0.0, 0.0]),
        (
            "mixed_normal_and_subnormal",
            [1.0, FLT_TRUE_MIN, -FLT_TRUE_MIN * 2.0],
            [1.0, 0.0, 0.0],
        ),
        (
            "mixed_threshold_and_subnormal",
            [COSINE_LOWER_BOUND_F32, FLT_TRUE_MIN, -FLT_TRUE_MIN],
            [1.0, 0.0, 0.0],
        ),
    ]

    results: dict[str, Any] = {
        "flt_min_normal": FLT_MIN,
        "sqrt_flt_min_f64": COSINE_LOWER_BOUND,
        "sqrt_flt_min_f32": COSINE_LOWER_BOUND_F32,
        "cases": {},
    }

    for label, a_vals, b_vals in fixtures:
        dim = len(a_vals)
        a_f32 = np.asarray(a_vals, dtype=np.float32)
        max_abs_a = float(np.max(np.abs(a_f32)))
        meets_guard = max_abs_a >= COSINE_LOWER_BOUND_F32

        res = _exec_rollback_operator(
            engine,
            f"""
            SELECT
                (CAST(:a AS vector({dim})) <=> CAST(:b AS vector({dim}))) AS cosine_distance,
                (1.0 - (CAST(:a AS vector({dim})) <=> CAST(:b AS vector({dim})))) AS cosine_similarity,
                inner_product(CAST(:a AS vector({dim})), CAST(:b AS vector({dim}))) AS dot_product,
                vector_norm(CAST(:a AS vector({dim}))) AS norm_a,
                vector_l2_squared_distance(CAST(:a AS vector({dim})), CAST(:z AS vector({dim}))) AS norm_a_sq
            """,
            {
                "a": _vec_literal(a_vals),
                "b": _vec_literal(b_vals),
                "z": _uniform_vec_literal(dim, 0.0),
            },
        )
        results["cases"][label] = {
            "max_abs_f32": max_abs_a,
            "meets_cosine_lower_guard": meets_guard,
            "pgvector": res,
        }

    return results


def validate_component_underflow_and_overflow(engine: Engine) -> dict[str, Any]:
    """Compare NumPy float32 conversion with PostgreSQL strtof parsing in vector_in."""
    test_scalars = [
        ("zero_pos", 0.0),
        ("zero_neg", -0.0),
        ("flt_min_normal", FLT_MIN),
        ("next_below_flt_min_normal", float(math.nextafter(FLT_MIN, 0.0))),
        ("flt_true_min", FLT_TRUE_MIN),
        ("next_above_flt_true_min", float(math.nextafter(FLT_TRUE_MIN, math.inf))),
        ("half_true_min_even_to_zero", 0.5 * FLT_TRUE_MIN),
        ("below_half_true_min", 0.49 * FLT_TRUE_MIN),
        ("above_half_true_min", 0.51 * FLT_TRUE_MIN),
        ("one_point_5_true_min_even", 1.5 * FLT_TRUE_MIN),
        ("neg_half_true_min_even_to_zero", -0.5 * FLT_TRUE_MIN),
        ("neg_above_half_true_min", -0.51 * FLT_TRUE_MIN),
        ("flt_max", FLT_MAX),
        ("above_flt_max_1e39", 1e39),
        ("neg_above_flt_max", -1e39),
    ]

    parser_rows = []
    for label, x64 in test_scalars:
        with np.errstate(over="ignore", under="ignore"):
            x32 = np.float32(x64)
        x32_py = float(x32)
        lit = "[" + repr(float(x64)) + "]"
        pg_res = _exec_rollback_operator(
            engine,
            "SELECT (CAST(:v AS vector(1))::real[])[1]::double precision",
            {"v": lit},
        )
        pg_val = pg_res["values"][0] if pg_res["accepted"] and pg_res["values"] else None
        exact_match = (
            pg_res["accepted"]
            and math.isfinite(x32_py)
            and pg_val is not None
            and float(pg_val) == x32_py
        ) or (not pg_res["accepted"] and not math.isfinite(x32_py))

        parser_rows.append(
            {
                "label": label,
                "float64": x64,
                "numpy_float32": x32_py if math.isfinite(x32_py) else str(x32_py),
                "nonzero_rounds_to_zero": bool(x64 != 0.0 and x32_py == 0.0),
                "is_overflow": bool(math.isinf(x32_py)),
                "pgvector_strtof": pg_res,
                "numpy_matches_pgvector_parser": exact_match,
            }
        )

    return {"scalar_boundary_parser_checks": parser_rows}


def validate_near_zero_and_max_dim(engine: Engine) -> dict[str, Any]:
    """Demonstrate L2/L1 zero distance for close distinct f64 vectors & max dimension 16000."""
    q = [1.0, 0.0]
    c1 = ("vec_b_closer_f64", [1.0 + 1e-9, 0.0])
    c2 = ("vec_a_farther_f64", [1.0 + 3e-9, 0.0])

    near_zero: dict[str, Any] = {}
    for metric, op in (("euclidean", "<->"), ("manhattan", "<+>")):
        with engine.connect() as conn:
            trans = conn.begin()
            try:
                rows = conn.execute(
                    text(
                        f"""
                        WITH cands(vector_id, embedding) AS (
                            VALUES
                                (:id1, CAST(:v1 AS vector(2))),
                                (:id2, CAST(:v2 AS vector(2)))
                        )
                        SELECT vector_id, (embedding {op} CAST(:q AS vector(2))) AS dist
                        FROM cands
                        ORDER BY dist ASC, vector_id COLLATE "C" ASC
                        """
                    ),
                    {
                        "id1": c1[0],
                        "v1": _vec_literal(c1[1]),
                        "id2": c2[0],
                        "v2": _vec_literal(c2[1]),
                        "q": _vec_literal(q),
                    },
                ).all()
                near_zero[metric] = {
                    "ordered_ids": [str(r[0]) for r in rows],
                    "distances": [float(r[1]) for r in rows],
                    "distinct_f64_collapsed_to_zero": all(float(r[1]) == 0.0 for r in rows),
                }
            finally:
                trans.rollback()

    # Max dimension 16000 vs 16001
    b_max = compute_upper_bound(MAX_DIM)
    lit_16000_a = _uniform_vec_literal(MAX_DIM, b_max["m_d_f32_safe"])
    lit_16000_b = _uniform_vec_literal(MAX_DIM, b_max["c_099"])
    lit_16001 = _uniform_vec_literal(MAX_DIM + 1, 0.1)

    dim_16000_res = _exec_rollback_operator(
        engine,
        "SELECT vector_dims(CAST(:a AS vector)), "
        "(CAST(:a AS vector) <=> CAST(:b AS vector)), "
        "(CAST(:a AS vector) <-> CAST(:b AS vector)), "
        "(CAST(:a AS vector) <+> CAST(:b AS vector))",
        {"a": lit_16000_a, "b": lit_16000_b},
    )
    dim_16001_res = _exec_rollback_operator(
        engine,
        "SELECT vector_dims(CAST(:a AS vector))",
        {"a": lit_16001},
    )
    return {
        "near_zero_l2_l1_collapse": near_zero,
        "max_dimension_16000": dim_16000_res,
        "over_max_dimension_16001": dim_16001_res,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Validate Step 15.6.18.1 Float32 Numeric Contract.")
    parser.add_argument("--secret-dir", type=Path, default=DEFAULT_SECRET_DIR)
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR)
    args = parser.parse_args()

    args.out_dir.mkdir(parents=True, exist_ok=True)
    engine = build_pgv_engine(args.secret_dir)
    try:
        csv_rows, upper_details = validate_dimension_upper_bounds(engine)
        lower_details = validate_cosine_lower_bound(engine)
        component_details = validate_component_underflow_and_overflow(engine)
        misc_details = validate_near_zero_and_max_dim(engine)
    finally:
        engine.dispose()

    now = datetime.now(UTC).isoformat()
    boundary_payload = {
        "executed_at_utc": now,
        "pgvector_version": "1.0.0",
        "postgresql_version": "17.12",
        "upper_bound_formula": "M_D = 0.25 * sqrt(FLT_MAX / D)",
        "cosine_lower_bound_formula": "max(abs(float32_components)) >= sqrt(FLT_MIN)",
        "dimension_upper_bounds": upper_details,
        "cosine_lower_bound": lower_details,
        "component_underflow_overflow": component_details,
        "near_zero_and_max_dim": misc_details,
    }
    (args.out_dir / "pgvector_operator_boundary_results.json").write_text(
        json.dumps(boundary_payload, indent=2), encoding="utf-8"
    )

    with (args.out_dir / "dimension_bounds.csv").open(
        "w", newline="", encoding="utf-8"
    ) as handle:
        writer = csv.DictWriter(handle, fieldnames=list(csv_rows[0].keys()))
        writer.writeheader()
        writer.writerows(csv_rows)

    all_upper_finite = all(row["all_finite_at_m_d"] for row in csv_rows)
    summary_payload = {
        "executed_at_utc": now,
        "pgvector_version": "1.0.0",
        "max_dimension": MAX_DIM,
        "float32_limits": {
            "flt_max": FLT_MAX,
            "flt_min_normal": FLT_MIN,
            "flt_true_min_subnormal": FLT_TRUE_MIN,
            "sqrt_flt_min_cosine_lower_f64": COSINE_LOWER_BOUND,
            "sqrt_flt_min_cosine_lower_f32": COSINE_LOWER_BOUND_F32,
        },
        "all_tested_dims_finite_at_m_d": all_upper_finite,
        "all_cosine_lower_bound_valid_cases_finite": all(
            c["pgvector"]["finite"]
            for c in lower_details["cases"].values()
            if c["meets_cosine_lower_guard"]
        ),
        "all_parser_checks_match_numpy": all(
            r["numpy_matches_pgvector_parser"]
            for r in component_details["scalar_boundary_parser_checks"]
        ),
        "dim_16000_accepted": misc_details["max_dimension_16000"]["accepted"],
        "dim_16001_rejected": not misc_details["over_max_dimension_16001"]["accepted"],
        "dimension_bounds_summary": csv_rows,
    }
    (args.out_dir / "numeric_contract_results.json").write_text(
        json.dumps(summary_payload, indent=2), encoding="utf-8"
    )
    print(f"Wrote Step 15.6.18.1 contract validation outputs to {args.out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
