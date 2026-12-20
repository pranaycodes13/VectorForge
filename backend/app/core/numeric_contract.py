from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from numbers import Real

import numpy as np
from numpy.typing import NDArray

from app.core.exceptions import (
    CollectionValidationError,
    DimensionMismatchError,
    VectorValidationError,
)

VECTOR_MAX_DIM = 16000
FLT32_MAX: float = float(np.finfo(np.float32).max)
FLT32_MIN: float = float(np.finfo(np.float32).tiny)
COSINE_LOWER_NORM_BOUND: float = math.sqrt(FLT32_MIN)


def validate_collection_dimension(dimension: object) -> int:
    """Validate collection dimension against the pgvector storage contract."""
    if isinstance(dimension, bool) or not isinstance(dimension, int):
        raise CollectionValidationError(
            "Collection dimension must be a positive integer"
        )
    if dimension <= 0:
        raise CollectionValidationError(
            "Collection dimension must be greater than zero"
        )
    if dimension > VECTOR_MAX_DIM:
        raise CollectionValidationError(
            f"Collection dimension {dimension} exceeds maximum supported "
            f"pgvector dimension ({VECTOR_MAX_DIM})"
        )
    return dimension


def float32_upper_bound(dimension: int) -> float:
    """Return the conservative dimension-aware upper component bound M_D."""
    dim = validate_collection_dimension(dimension)
    return 0.25 * math.sqrt(FLT32_MAX / dim)


def max_safe_float32_component(dimension: int) -> float:
    """Return the largest IEEE-754 float32 scalar satisfying <= M_D."""
    raw_limit = float32_upper_bound(dimension)
    candidate = np.float32(raw_limit)
    if float(candidate) > raw_limit:
        candidate = np.nextafter(candidate, np.float32(-np.inf))
    return float(candidate)


def quantize_float32_values(
    values: object,
    *,
    expected_dimension: int | None = None,
    metric: str | None = None,
    reject_zero_vector: bool = False,
) -> NDArray[np.float32]:
    """Validate raw vector components and quantize deterministically to float32."""
    if (
        values is None
        or isinstance(values, (str, bytes, bytearray, Mapping))
        or not isinstance(values, Iterable)
    ):
        raise VectorValidationError("Vector values must be an iterable sequence")

    raw_list: list[float] = []
    for item in values:
        if isinstance(item, bool) or not isinstance(item, (Real, np.number)):
            raise VectorValidationError(
                "Vector components must be finite real numbers"
            )
        f64_value = float(item)
        if not math.isfinite(f64_value):
            raise VectorValidationError(
                "Vector components must be finite numbers (NaN/Inf rejected)"
            )
        raw_list.append(f64_value)

    dim = len(raw_list)
    if dim == 0:
        raise VectorValidationError("Vector values cannot be empty")
    if dim > VECTOR_MAX_DIM:
        raise VectorValidationError(
            f"Vector dimension {dim} exceeds maximum supported "
            f"pgvector dimension ({VECTOR_MAX_DIM})"
        )
    if expected_dimension is not None and dim != expected_dimension:
        raise DimensionMismatchError(
            f"Vector dimension mismatch: expected {expected_dimension}, "
            f"got {dim}"
        )

    f64_array = np.asarray(raw_list, dtype=np.float64)
    with np.errstate(over="ignore", under="ignore"):
        f32_array = f64_array.astype(np.float32)

    if not bool(np.all(np.isfinite(f32_array))):
        raise VectorValidationError("Vector component overflows float32")

    if bool(np.any((f64_array != 0.0) & (f32_array == 0.0))):
        raise VectorValidationError(
            "Nonzero vector component underflows to zero in float32"
        )

    # Normalize -0.0 to +0.0 so exact zero checks are unambiguous.
    f32_array = np.where(f32_array == 0.0, np.float32(0.0), f32_array)

    upper_bound = float32_upper_bound(dim)
    safe_f32_max = max_safe_float32_component(dim)
    max_abs = float(np.max(np.abs(f32_array).astype(np.float64)))
    if max_abs > upper_bound:
        raise VectorValidationError(
            f"Vector component exceeds safe float32 bound for dimension {dim} "
            f"(max allowed: {safe_f32_max})"
        )

    if max_abs == 0.0:
        if reject_zero_vector or metric == "cosine":
            raise VectorValidationError(
                "Cosine distance is undefined for zero vectors"
            )
    elif max_abs < COSINE_LOWER_NORM_BOUND:
        raise VectorValidationError(
            "Nonzero vector fails safe float32 cosine lower norm bound "
            f"(max component {max_abs:.6e} < {COSINE_LOWER_NORM_BOUND:.6e})"
        )

    return np.ascontiguousarray(f32_array, dtype=np.float32)


def float32_array_to_tuple(array: NDArray[np.float32]) -> tuple[float, ...]:
    """Convert a quantized 1D float32 array to an immutable tuple of floats."""
    return tuple(array.tolist())


def float32_array_to_list(array: NDArray[np.float32]) -> list[float]:
    """Convert a quantized 1D float32 array to exact float32 Python scalars."""
    return list(array.tolist())


def validate_finite_search_distance(distance: object) -> float:
    """Validate that a database-computed search distance is finite."""
    if isinstance(distance, bool) or not isinstance(distance, (Real, np.number)):
        raise VectorValidationError("Search produced an invalid distance value")
    value = float(distance)
    if not math.isfinite(value):
        raise VectorValidationError(
            "Search produced non-finite numerical distance"
        )
    return value
