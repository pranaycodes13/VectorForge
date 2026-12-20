"""Step 15.6.18.1 isolated experiment tests: Float32 Numeric Contract against pgvector 1.0.0."""

from __future__ import annotations

import math
import sys
from pathlib import Path

import numpy as np
import pytest
from sqlalchemy.exc import DataError, OperationalError

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SCRIPTS_DIR = _REPO_ROOT / "scripts"
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

from validate_pgvector_numeric_contract import (
    COSINE_LOWER_BOUND_F32,
    DEFAULT_SECRET_DIR,
    FLT_MAX,
    FLT_MIN,
    FLT_TRUE_MIN,
    MAX_DIM,
    UPPER_BOUND_DIMS,
    _exec_rollback_operator,
    _orthogonal_pair_literals,
    _uniform_vec_literal,
    _vec_literal,
    build_pgv_engine,
    compute_upper_bound,
)


@pytest.fixture(scope="module")
def pgv_engine():
    if not (DEFAULT_SECRET_DIR / "runtime_password.txt").is_file():
        pytest.skip("pgvector experiment secret file missing")
    engine = build_pgv_engine(DEFAULT_SECRET_DIR)
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.mark.parametrize("dim", UPPER_BOUND_DIMS)
def test_dimension_aware_upper_bound_all_operators_finite(pgv_engine, dim: int) -> None:
    """Verify M_D = 0.25 * sqrt(FLT_MAX / D) keeps L2, L1, and Cosine finite."""
    bounds = compute_upper_bound(dim)
    m_d = bounds["m_d_f32_safe"]
    pos_lit = _uniform_vec_literal(dim, m_d)
    neg_lit = _uniform_vec_literal(dim, -m_d)

    # Worst-case L2 & L2^2 + Manhattan + Cosine same/opposite in rollback transaction
    res = _exec_rollback_operator(
        pgv_engine,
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
            (a <=> b)
        FROM v
        """,
        {"a": pos_lit, "b": neg_lit},
    )
    assert res["accepted"] is True
    assert res["finite"] is True
    l2_dist, l2_sq, l1_dist, cos_same, cos_opp = res["values"]
    assert math.isfinite(l2_sq) and l2_sq < FLT_MAX
    assert math.isfinite(l2_dist)
    assert math.isfinite(l1_dist) and l1_dist < FLT_MAX
    assert cos_same == pytest.approx(0.0, abs=1e-6)
    assert cos_opp == pytest.approx(2.0, abs=1e-6)

    if dim >= 2:
        oa, ob = _orthogonal_pair_literals(dim, m_d)
        ortho = _exec_rollback_operator(
            pgv_engine,
            f"SELECT (CAST(:a AS vector({dim})) <=> CAST(:b AS vector({dim})))",
            {"a": oa, "b": ob},
        )
        assert ortho["finite"] is True
        assert ortho["values"][0] == pytest.approx(1.0, abs=1e-6)


def test_upper_bound_margin_around_m_d(pgv_engine) -> None:
    """Verify 0.99*M_D, below_M_D, and -M_D remain well-behaved across operators."""
    b = compute_upper_bound(128)
    for mag in (b["c_099"], b["below_f32"], -b["m_d_f32_safe"]):
        lit_a = _uniform_vec_literal(128, mag)
        lit_b = _uniform_vec_literal(128, -mag)
        res = _exec_rollback_operator(
            pgv_engine,
            "SELECT (CAST(:a AS vector(128)) <-> CAST(:b AS vector(128))), "
            "(CAST(:a AS vector(128)) <+> CAST(:b AS vector(128))), "
            "(CAST(:a AS vector(128)) <=> CAST(:b AS vector(128)))",
            {"a": lit_a, "b": lit_b},
        )
        assert res["finite"] is True


def test_cosine_lower_norm_guard_and_subthreshold_failure(pgv_engine) -> None:
    """Verify max(|x_f32|) >= sqrt(FLT_MIN) guarantees normal norm^2 & finite cosine."""
    below = float(np.nextafter(np.float32(COSINE_LOWER_BOUND_F32), np.float32(0.0)))

    # At and above threshold -> finite normal squared norm >= FLT_MIN
    for val in (COSINE_LOWER_BOUND_F32, -COSINE_LOWER_BOUND_F32):
        res = _exec_rollback_operator(
            pgv_engine,
            "SELECT (CAST(:a AS vector(3)) <=> CAST(:b AS vector(3))), "
            "vector_l2_squared_distance(CAST(:a AS vector(3)), CAST(:z AS vector(3)))",
            {
                "a": _vec_literal([val, 0.0, 0.0]),
                "b": _vec_literal([1.0, 0.0, 0.0]),
                "z": _vec_literal([0.0, 0.0, 0.0]),
            },
        )
        assert res["finite"] is True
        assert res["values"][1] >= FLT_MIN * (1.0 - 1e-6)

    # Just below threshold still finite until subnormal norm^2 underflows to 0
    sub_res = _exec_rollback_operator(
        pgv_engine,
        "SELECT (CAST(:a AS vector(3)) <=> CAST(:b AS vector(3)))",
        {"a": _vec_literal([below, 0.0, 0.0]), "b": _vec_literal([1.0, 0.0, 0.0])},
    )
    assert sub_res["finite"] is True

    # Far below sqrt(FLT_MIN): orthogonal subnormals produce NaN; 45deg produces bogus 0.0 clamp!
    bogus_45 = _exec_rollback_operator(
        pgv_engine,
        "SELECT (CAST(:a AS vector(3)) <=> CAST(:b AS vector(3)))",
        {"a": _vec_literal([FLT_TRUE_MIN, FLT_TRUE_MIN, 0.0]), "b": _vec_literal([1.0, 0.0, 0.0])},
    )
    assert bogus_45["values"][0] == 0.0  # +Inf clamped to 1.0 -> 1.0 - 1.0 = 0.0

    ortho_nan = _exec_rollback_operator(
        pgv_engine,
        "SELECT (CAST(:a AS vector(3)) <=> CAST(:b AS vector(3)))",
        {"a": _vec_literal([FLT_TRUE_MIN, FLT_TRUE_MIN, 0.0]), "b": _vec_literal([0.0, 0.0, 1.0])},
    )
    assert ortho_nan["finite"] is False
    assert ortho_nan["values"][0] == "nan"


def test_zero_vectors_across_all_metrics(pgv_engine) -> None:
    """Zero vectors yield finite L2/L1 and NaN cosine in raw pgvector SQL."""
    res = _exec_rollback_operator(
        pgv_engine,
        "SELECT (CAST(:z AS vector(3)) <-> CAST(:b AS vector(3))), "
        "(CAST(:z AS vector(3)) <+> CAST(:b AS vector(3))), "
        "(CAST(:z AS vector(3)) <=> CAST(:b AS vector(3)))",
        {"z": _vec_literal([0.0, 0.0, 0.0]), "b": _vec_literal([1.0, 2.0, 2.0])},
    )
    assert res["accepted"] is True
    assert res["values"][0] == pytest.approx(3.0)
    assert res["values"][1] == pytest.approx(5.0)
    assert res["values"][2] == "nan"


def test_subnormal_underflow_and_strtof_discrepancy(pgv_engine) -> None:
    """Verify strict component underflow detection and strtof decimal rounding nuance."""
    # Exact 0.5 * FLT_TRUE_MIN rounds to 0.0 in both NumPy and PostgreSQL strtof
    half_lit = "[" + repr(0.5 * FLT_TRUE_MIN) + "]"
    half_res = _exec_rollback_operator(
        pgv_engine,
        "SELECT (CAST(:v AS vector(1))::real[])[1]::double precision",
        {"v": half_lit},
    )
    assert half_res["values"][0] == 0.0

    # Above 0.5 * FLT_TRUE_MIN remains nonzero subnormal
    above_half_lit = "[" + repr(0.51 * FLT_TRUE_MIN) + "]"
    above_res = _exec_rollback_operator(
        pgv_engine,
        "SELECT (CAST(:v AS vector(1))::real[])[1]::double precision",
        {"v": above_half_lit},
    )
    assert above_res["values"][0] == FLT_TRUE_MIN

    # Pre-converting via np.float32 before formatting prevents strtof halfway divergence at 1.5 * FLT_TRUE_MIN
    val_15 = 1.5 * FLT_TRUE_MIN
    f32_preconverted = float(np.float32(val_15))
    pre_res = _exec_rollback_operator(
        pgv_engine,
        "SELECT (CAST(:v AS vector(1))::real[])[1]::double precision",
        {"v": "[" + repr(f32_preconverted) + "]"},
    )
    assert pre_res["values"][0] == f32_preconverted


def test_float32_overflow_and_whole_vector_collapse(pgv_engine) -> None:
    """Float32 overflow is rejected with DataError; whole-vector collapse causes cosine NaN."""
    over = _exec_rollback_operator(
        pgv_engine,
        "SELECT CAST(:v AS vector(1))",
        {"v": "[" + repr(1e39) + "]"},
    )
    assert over["accepted"] is False
    assert over["error"] == DataError.__name__

    collapse = _exec_rollback_operator(
        pgv_engine,
        "SELECT (CAST(:a AS vector(3)) <=> CAST(:b AS vector(3)))",
        {"a": _vec_literal([1e-50, -1e-60, 1e-200]), "b": _vec_literal([1.0, 0.0, 0.0])},
    )
    assert collapse["finite"] is False
    assert collapse["values"][0] == "nan"


def test_near_tie_and_exact_tie_breaking_l2_l1_cosine(pgv_engine) -> None:
    """Near-equal f64 vectors collapse to equal f32 distance and tie-break by vector_id."""
    from sqlalchemy import text

    with pgv_engine.connect() as conn:
        trans = conn.begin()
        try:
            rows = conn.execute(
                text(
                    """
                    WITH cands(vector_id, embedding) AS (
                        VALUES
                            ('vec_b', CAST(:v1 AS vector(2))),
                            ('vec_a', CAST(:v2 AS vector(2)))
                    )
                    SELECT vector_id, (embedding <-> CAST(:q AS vector(2))) AS dist
                    FROM cands
                    ORDER BY dist ASC, vector_id COLLATE "C" ASC
                    """
                ),
                {
                    "v1": _vec_literal([1.0 + 1e-9, 0.0]),
                    "v2": _vec_literal([1.0 + 3e-9, 0.0]),
                    "q": _vec_literal([1.0, 0.0]),
                },
            ).all()
            assert [str(r[0]) for r in rows] == ["vec_a", "vec_b"]
            assert [float(r[1]) for r in rows] == [0.0, 0.0]
        finally:
            trans.rollback()


def test_non_finite_distance_detection_and_max_dimension_16000(pgv_engine) -> None:
    """Verify max dimension 16000 accepted, 16001 rejected, and NaN/Inf detection."""
    b_max = compute_upper_bound(MAX_DIM)
    ok_16k = _exec_rollback_operator(
        pgv_engine,
        "SELECT vector_dims(CAST(:a AS vector)), "
        "(CAST(:a AS vector) <-> CAST(:b AS vector)), "
        "(CAST(:a AS vector) <+> CAST(:b AS vector)), "
        "(CAST(:a AS vector) <=> CAST(:b AS vector))",
        {
            "a": _uniform_vec_literal(MAX_DIM, b_max["m_d_f32_safe"]),
            "b": _uniform_vec_literal(MAX_DIM, b_max["c_099"]),
        },
    )
    assert ok_16k["accepted"] is True
    assert ok_16k["finite"] is True
    assert ok_16k["values"][0] == 16000.0

    over_16k = _exec_rollback_operator(
        pgv_engine,
        "SELECT vector_dims(CAST(:a AS vector))",
        {"a": _uniform_vec_literal(MAX_DIM + 1, 0.1)},
    )
    assert over_16k["accepted"] is False
    assert over_16k["error"] == OperationalError.__name__
