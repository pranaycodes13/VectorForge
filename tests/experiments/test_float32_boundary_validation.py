"""Step 15.6.18 isolated experiment tests: float32 boundaries & pgvector edge behaviors."""

from __future__ import annotations

import math
import sys
from pathlib import Path

import numpy as np
import pytest
from sqlalchemy.exc import DataError

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SCRIPTS_DIR = _REPO_ROOT / "scripts"
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

from benchmark_float32_boundaries import (  # noqa: E402
    DEFAULT_SECRET_DIR,
    FLT_MAX,
    FLT_MIN_NORMAL,
    FLT_TRUE_MIN,
    _probe_pgvector_cast_single,
    _probe_pgvector_pair,
    _run_rank_inversion_fixture,
    build_pgv_readonly_engine,
    scalar_conversion_metrics,
)


@pytest.fixture(scope="module")
def pgv_readonly_engine():
    if not (DEFAULT_SECRET_DIR / "runtime_password.txt").is_file():
        pytest.skip("pgvector experiment secret file not found")
    engine = build_pgv_readonly_engine(DEFAULT_SECRET_DIR)
    try:
        yield engine
    finally:
        engine.dispose()


def test_subnormal_conversion_thresholds() -> None:
    m_true_min = scalar_conversion_metrics(FLT_TRUE_MIN)
    assert m_true_min["is_finite"] is True
    assert m_true_min["nonzero_became_zero"] is False
    assert m_true_min["is_nonzero_subnormal"] is True

    m_half_even = scalar_conversion_metrics(FLT_TRUE_MIN * 0.5)
    assert m_half_even["nonzero_became_zero"] is True

    m_above_half = scalar_conversion_metrics(FLT_TRUE_MIN * 0.51)
    assert m_above_half["nonzero_became_zero"] is False
    assert m_above_half["is_nonzero_subnormal"] is True

    m_normal = scalar_conversion_metrics(FLT_MIN_NORMAL)
    assert m_normal["is_nonzero_subnormal"] is False
    assert m_normal["abs_error"] == 0.0


def test_overflow_detection_and_pgvector_cast(pgv_readonly_engine) -> None:
    max_conv = scalar_conversion_metrics(FLT_MAX)
    assert max_conv["is_finite"] is True
    assert _probe_pgvector_cast_single(pgv_readonly_engine, FLT_MAX)["accepted"] is True

    over_conv = scalar_conversion_metrics(1e39)
    assert over_conv["is_overflow"] is True
    cast_res = _probe_pgvector_cast_single(pgv_readonly_engine, 1e39)
    assert cast_res["accepted"] is False
    assert cast_res["error"] == DataError.__name__


def test_whole_vector_underflow_collapse_produces_cosine_nan(pgv_readonly_engine) -> None:
    tiny = [1e-50, -1e-60, 1e-200]
    res = _probe_pgvector_pair(pgv_readonly_engine, "cosine", tiny, [1.0, 0.0, 0.0])
    assert res["vectorforge_float64"]["success"] is True
    assert res["vectorforge_float64"]["is_finite"] is True
    assert res["pgvector"]["is_nan"] is True


def test_subnormal_and_large_magnitude_pgvector_instabilities(pgv_readonly_engine) -> None:
    # Subnormal Euclidean norm squared underflows to 0.0; cosine yields NaN
    sub_a = [FLT_TRUE_MIN * 4.0, 0.0, 0.0]
    sub_b = [FLT_TRUE_MIN * 8.0, 0.0, 0.0]
    cos_sub = _probe_pgvector_pair(pgv_readonly_engine, "cosine", sub_a, sub_b)
    l2_sub = _probe_pgvector_pair(pgv_readonly_engine, "euclidean", sub_a, sub_b)
    l1_sub = _probe_pgvector_pair(pgv_readonly_engine, "manhattan", sub_a, sub_b)
    assert cos_sub["pgvector"]["is_nan"] is True
    assert l2_sub["pgvector"]["distance"] == 0.0
    assert math.isclose(l1_sub["pgvector"]["distance"], FLT_TRUE_MIN * 4.0, rel_tol=1e-6)

    # Large finite components above ~sqrt(FLT_MAX) overflow pgvector's unscaled dot/squared norm
    large_a = [1e20] * 128
    large_b = [-1e20] * 128
    cos_lg = _probe_pgvector_pair(pgv_readonly_engine, "cosine", large_a, large_b)
    l2_lg = _probe_pgvector_pair(pgv_readonly_engine, "euclidean", large_a, large_b)
    l1_lg = _probe_pgvector_pair(pgv_readonly_engine, "manhattan", large_a, large_b)
    assert cos_lg["vectorforge_float64"]["is_finite"] is True
    assert l2_lg["vectorforge_float64"]["is_finite"] is True
    assert cos_lg["pgvector"]["is_nan"] is True
    assert l2_lg["pgvector"]["is_inf"] is True
    assert l1_lg["pgvector"]["is_finite"] is True


def test_close_distance_rank_inversion_fixture(pgv_readonly_engine) -> None:
    res = _run_rank_inversion_fixture(pgv_readonly_engine)
    assert res["float64_order"] == ["cand_z_closer_f64", "cand_a_farther_f64"]
    assert res["pgvector_float32_order"] == ["cand_a_farther_f64", "cand_z_closer_f64"]
    assert res["rank_inverted_due_to_float32_quantization"] is True
