
import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass

import numpy as np

from app.core.exceptions import (
    DimensionMismatchError,
    VectorValidationError,
)


@dataclass(frozen=True, slots=True)
class PreparedCosineQuery:
    """Pre-scaled query vector and norm for repeated batch cosine scoring."""

    scaled_query: np.ndarray
    norm: float
    dimension: int


def _validate_pair(
    a: Sequence[float],
    b: Sequence[float],
) -> tuple[tuple[float, ...], tuple[float, ...]]:

    if not a or not b:
        raise VectorValidationError(
            "Vectors cannot be empty"
        )

    if len(a) != len(b):
        raise DimensionMismatchError(
            "Vector dimensions must match"
        )

    for values in (a, b):
        if any(
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
            for value in values
        ):
            raise VectorValidationError(
                "Vector values must be finite numbers"
            )

    return tuple(a), tuple(b)


def _validate_1d_query(query: Sequence[float] | np.ndarray) -> np.ndarray:
    if isinstance(query, np.ndarray):
        if (
            query.dtype == np.bool_
            or not np.issubdtype(query.dtype, np.number)
            or query.ndim != 1
        ):
            raise VectorValidationError("Query vector must be a 1D numeric array")
        if query.shape[0] == 0:
            raise VectorValidationError("Vectors cannot be empty")
        arr = np.asarray(query, dtype=np.float64)
        if not bool(np.all(np.isfinite(arr))):
            raise VectorValidationError("Vector values must be finite numbers")
        return arr

    if isinstance(query, (str, bytes)) or not isinstance(query, Sequence):
        raise VectorValidationError("Query vector must be a sequence of numbers")
    if not query:
        raise VectorValidationError("Vectors cannot be empty")
    if any(
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        for value in query
    ):
        raise VectorValidationError("Vector values must be finite numbers")
    return np.asarray(query, dtype=np.float64)


def _validate_2d_matrix(
    vector_matrix: Sequence[Sequence[float]] | np.ndarray,
    expected_dim: int,
) -> np.ndarray:
    if isinstance(vector_matrix, np.ndarray):
        if (
            vector_matrix.dtype == np.bool_
            or not np.issubdtype(vector_matrix.dtype, np.number)
        ):
            raise VectorValidationError("Vector values must be finite numbers")
        if vector_matrix.ndim != 2:
            raise VectorValidationError(
                "Candidate vector matrix must be 2-dimensional"
            )
        if vector_matrix.shape[0] == 0:
            return np.empty((0, expected_dim), dtype=np.float64)
        if vector_matrix.shape[1] == 0:
            raise VectorValidationError("Vectors cannot be empty")
        if vector_matrix.shape[1] != expected_dim:
            raise DimensionMismatchError("Vector dimensions must match")
        arr = np.asarray(vector_matrix, dtype=np.float64)
        if not bool(np.all(np.isfinite(arr))):
            raise VectorValidationError("Vector values must be finite numbers")
        return arr

    if isinstance(vector_matrix, (str, bytes)) or not isinstance(
        vector_matrix, Sequence
    ):
        raise VectorValidationError(
            "Candidate vector matrix must be a sequence of vectors"
        )
    if len(vector_matrix) == 0:
        return np.empty((0, expected_dim), dtype=np.float64)

    for row in vector_matrix:
        if isinstance(row, (str, bytes)) or not isinstance(row, Sequence):
            raise VectorValidationError(
                "Candidate vector matrix must contain vector sequences"
            )
        if len(row) == 0:
            raise VectorValidationError("Vectors cannot be empty")
        if len(row) != expected_dim:
            raise DimensionMismatchError("Vector dimensions must match")
        if any(
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
            for value in row
        ):
            raise VectorValidationError("Vector values must be finite numbers")

    return np.asarray(vector_matrix, dtype=np.float64)


def prepare_cosine_query(
    query_vector: Sequence[float] | np.ndarray,
) -> PreparedCosineQuery:
    """Validate and pre-scale a query vector once for batch cosine scoring."""
    q_arr = _validate_1d_query(query_vector)
    q_max = float(np.max(np.abs(q_arr)))
    if q_max == 0.0:
        raise VectorValidationError(
            "Cosine distance is undefined for zero vectors"
        )
    q_scaled = q_arr / q_max
    q_norm = float(np.linalg.norm(q_scaled))
    if not math.isfinite(q_norm) or q_norm == 0.0:
        raise VectorValidationError(
            "Cosine distance is undefined for zero vectors"
        )
    return PreparedCosineQuery(
        scaled_query=q_scaled,
        norm=q_norm,
        dimension=int(q_arr.shape[0]),
    )


def cosine_distances(
    query_vector: Sequence[float] | np.ndarray,
    vector_matrix: Sequence[Sequence[float]] | np.ndarray,
    *,
    prepared_query: PreparedCosineQuery | None = None,
) -> np.ndarray:
    """Compute float64 cosine distances for a batch of candidate vectors."""
    prepared = (
        prepared_query
        if prepared_query is not None
        else prepare_cosine_query(query_vector)
    )
    matrix = _validate_2d_matrix(vector_matrix, prepared.dimension)
    if matrix.shape[0] == 0:
        return np.empty(0, dtype=np.float64)

    max_rows = np.max(np.abs(matrix), axis=1)
    if bool(np.any(max_rows == 0.0)):
        raise VectorValidationError(
            "Cosine distance is undefined for zero vectors"
        )

    scaled_matrix = matrix / max_rows[:, np.newaxis]
    row_norms = np.linalg.norm(scaled_matrix, axis=1)
    dot_products = scaled_matrix @ prepared.scaled_query
    similarities = np.clip(
        dot_products / (row_norms * prepared.norm),
        -1.0,
        1.0,
    )
    distances = 1.0 - similarities
    if not bool(np.all(np.isfinite(distances))):
        raise VectorValidationError("Vector values must be finite numbers")
    return distances


def euclidean_distances(
    query_vector: Sequence[float] | np.ndarray,
    vector_matrix: Sequence[Sequence[float]] | np.ndarray,
    *,
    prepared_query: np.ndarray | None = None,
) -> np.ndarray:
    """Compute float64 Euclidean distances for a batch of candidate vectors."""
    q_arr = (
        prepared_query
        if prepared_query is not None
        else _validate_1d_query(query_vector)
    )
    matrix = _validate_2d_matrix(vector_matrix, int(q_arr.shape[0]))
    if matrix.shape[0] == 0:
        return np.empty(0, dtype=np.float64)

    distances = np.linalg.norm(matrix - q_arr, axis=1)
    if not bool(np.all(np.isfinite(distances))):
        raise VectorValidationError("Vector values must be finite numbers")
    return distances


def manhattan_distances(
    query_vector: Sequence[float] | np.ndarray,
    vector_matrix: Sequence[Sequence[float]] | np.ndarray,
    *,
    prepared_query: np.ndarray | None = None,
) -> np.ndarray:
    """Compute float64 Manhattan distances for a batch of candidate vectors."""
    q_arr = (
        prepared_query
        if prepared_query is not None
        else _validate_1d_query(query_vector)
    )
    matrix = _validate_2d_matrix(vector_matrix, int(q_arr.shape[0]))
    if matrix.shape[0] == 0:
        return np.empty(0, dtype=np.float64)

    distances = np.sum(np.abs(matrix - q_arr), axis=1)
    if not bool(np.all(np.isfinite(distances))):
        raise VectorValidationError("Vector values must be finite numbers")
    return distances


def euclidean_distance(a, b) -> float:
    a, b = _validate_pair(a, b)

    return math.sqrt(
        sum((x - y) ** 2 for x, y in zip(a, b))
    )


def manhattan_distance(a, b) -> float:
    a, b = _validate_pair(a, b)

    return sum(
        abs(x - y) for x, y in zip(a, b)
    )


def cosine_distance(a, b) -> float:
    a, b = _validate_pair(a, b)

    max_a = max(abs(x) for x in a)
    max_b = max(abs(y) for y in b)

    if max_a == 0 or max_b == 0:
        raise VectorValidationError(
            "Cosine distance is undefined for zero vectors"
        )

    scaled_a = tuple(x / max_a for x in a)
    scaled_b = tuple(y / max_b for y in b)

    dot_product = sum(
        x * y for x, y in zip(scaled_a, scaled_b)
    )

    norm_a = math.sqrt(sum(x * x for x in scaled_a))
    norm_b = math.sqrt(sum(y * y for y in scaled_b))

    similarity = dot_product / (norm_a * norm_b)
    similarity = max(-1.0, min(1.0, similarity))

    return 1.0 - similarity


DISTANCE_METRICS = {
    "euclidean": euclidean_distance,
    "manhattan": manhattan_distance,
    "cosine": cosine_distance,
}

BATCH_DISTANCE_METRICS: dict[
    str,
    Callable[..., np.ndarray],
] = {
    "euclidean": euclidean_distances,
    "manhattan": manhattan_distances,
    "cosine": cosine_distances,
}
