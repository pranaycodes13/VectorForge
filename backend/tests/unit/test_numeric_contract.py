import math

import numpy as np
import pytest

from app.core.exceptions import (
    CollectionValidationError,
    DimensionMismatchError,
    VectorValidationError,
)
from app.core.numeric_contract import (
    COSINE_LOWER_NORM_BOUND,
    FLT32_MAX,
    FLT32_MIN,
    VECTOR_MAX_DIM,
    float32_array_to_tuple,
    float32_upper_bound,
    max_safe_float32_component,
    quantize_float32_values,
    validate_collection_dimension,
    validate_finite_search_distance,
)


def test_dimension_validation_contract():
    assert validate_collection_dimension(1) == 1
    assert validate_collection_dimension(128) == 128
    assert validate_collection_dimension(VECTOR_MAX_DIM) == 16000

    for bad_dim in (0, -1, 16001, True, False, 1.5, "128"):
        with pytest.raises(CollectionValidationError):
            validate_collection_dimension(bad_dim)


@pytest.mark.parametrize(
    "dim", [1, 16, 128, 384, 768, 1536, 4096, 8192, 16000]
)
def test_dimension_aware_upper_bound_accepts_safe_and_rejects_above(dim: int):
    expected_m_d = 0.25 * math.sqrt(FLT32_MAX / dim)
    assert float32_upper_bound(dim) == pytest.approx(expected_m_d)

    safe_val = max_safe_float32_component(dim)
    assert abs(safe_val) <= expected_m_d

    safe_vec = [0.0] * dim
    safe_vec[0] = safe_val
    quantized = quantize_float32_values(safe_vec, expected_dimension=dim)
    assert quantized.dtype == np.float32
    assert float(quantized[0]) == safe_val

    too_large = float(np.nextafter(np.float32(safe_val), np.float32(np.inf)))
    bad_vec = [0.0] * dim
    bad_vec[0] = too_large
    with pytest.raises(VectorValidationError, match="safe float32 bound"):
        quantize_float32_values(bad_vec, expected_dimension=dim)


def test_float32_quantization_and_ties_to_even_precision():
    half_true_min = float(np.finfo(np.float32).smallest_subnormal)
    halfway = 1.5 * half_true_min
    expected_subnormal = float(np.float32(halfway))

    arr = quantize_float32_values([1.0, halfway, 3.141592653589793])
    assert arr.dtype == np.float32
    assert float32_array_to_tuple(arr) == (
        1.0,
        expected_subnormal,
        float(np.float32(3.141592653589793)),
    )


def test_strict_component_underflow_rejected():
    tiny_half = 0.5 * float(np.finfo(np.float32).smallest_subnormal)
    for bad in ([tiny_half, 0.0], [1.0, 1e-50], [1.0, 1e-200]):
        with pytest.raises(VectorValidationError, match="underflows to zero"):
            quantize_float32_values(bad)


def test_subnormal_allowed_only_with_safe_norm_component():
    # Subnormal component alongside normal component passes
    arr = quantize_float32_values([1.0, 1e-42, -0.0])
    assert float(arr[0]) == 1.0
    assert float(arr[1]) == float(np.float32(1e-42))
    assert math.copysign(1.0, float(arr[2])) == 1.0

    # All-subnormal nonzero vector fails cosine lower norm bound
    with pytest.raises(VectorValidationError, match="lower norm bound"):
        quantize_float32_values([1e-42, 1e-42])

    # Nonzero below sqrt(FLT_MIN) fails
    below_guard = float(
        np.nextafter(np.float32(COSINE_LOWER_NORM_BOUND), np.float32(0.0))
    )
    if below_guard >= COSINE_LOWER_NORM_BOUND:
        below_guard = float(
            np.nextafter(np.float32(below_guard), np.float32(0.0))
        )
    with pytest.raises(VectorValidationError, match="lower norm bound"):
        quantize_float32_values([below_guard, 0.0])

    # First float32 >= sqrt(FLT_MIN) passes
    at_or_above = np.float32(COSINE_LOWER_NORM_BOUND)
    if float(at_or_above) < COSINE_LOWER_NORM_BOUND:
        at_or_above = np.nextafter(at_or_above, np.float32(np.inf))
    ok = quantize_float32_values([float(at_or_above), 0.0])
    assert float(ok[0]) == float(at_or_above)


def test_zero_vector_semantics_and_non_finite_rejection():
    zero = quantize_float32_values([0.0, -0.0], metric="euclidean")
    assert float32_array_to_tuple(zero) == (0.0, 0.0)
    assert math.copysign(1.0, float(zero[1])) == 1.0

    zero_l1 = quantize_float32_values([0.0, 0.0], metric="manhattan")
    assert float32_array_to_tuple(zero_l1) == (0.0, 0.0)

    with pytest.raises(VectorValidationError, match="zero vectors"):
        quantize_float32_values([0.0, 0.0], metric="cosine")

    with pytest.raises(VectorValidationError, match="overflows float32"):
        quantize_float32_values([1e39, 0.0])

    for bad in ([float("nan")], [float("inf")], [float("-inf")], [True, 1.0]):
        with pytest.raises(VectorValidationError):
            quantize_float32_values(bad)

    with pytest.raises(DimensionMismatchError):
        quantize_float32_values([1.0, 2.0], expected_dimension=3)


def test_validate_finite_search_distance():
    assert validate_finite_search_distance(0.25) == 0.25
    assert validate_finite_search_distance(np.float64(1.5)) == 1.5
    for bad in (float("nan"), float("inf"), float("-inf"), True, "0.5"):
        with pytest.raises(VectorValidationError):
            validate_finite_search_distance(bad)


def test_cosine_lower_guard_matches_flt_min_sqrt():
    assert COSINE_LOWER_NORM_BOUND == pytest.approx(math.sqrt(FLT32_MIN))
