import math
from collections.abc import Callable, Iterable, Mapping, Sequence
from numbers import Real

import numpy as np

from app.core.distance import BATCH_DISTANCE_METRICS, DISTANCE_METRICS
from app.core.exceptions import (
    UnsupportedMetricError,
    VectorValidationError,
)
from app.core.vector import Vector


def validate_k(k: object) -> int:
    """Validate that top-k is a positive integer (excluding booleans)."""
    if isinstance(k, bool) or not isinstance(k, int) or k <= 0:
        raise VectorValidationError("k must be a positive integer")
    return k


def validate_metric_name(metric: object) -> str:
    """Validate and return a supported distance metric name."""
    if not isinstance(metric, str) or metric not in DISTANCE_METRICS:
        raise UnsupportedMetricError(
            f"Unsupported distance metric: {metric!r}"
        )
    return metric


def resolve_metric(
    metric: object,
) -> Callable[[Sequence[float], Sequence[float]], float]:
    """Resolve a supported distance metric name to its distance function."""
    return DISTANCE_METRICS[validate_metric_name(metric)]


def resolve_batch_metric(
    metric: object,
) -> Callable[..., np.ndarray]:
    """Resolve a supported distance metric name to its vectorized batch function."""
    if not isinstance(metric, str) or metric not in BATCH_DISTANCE_METRICS:
        raise UnsupportedMetricError(
            f"Unsupported distance metric: {metric!r}"
        )
    return BATCH_DISTANCE_METRICS[metric]


def validate_query(
    query: Iterable[float] | Vector,
    *,
    metric: str | None = None,
) -> tuple[float, ...]:
    """Validate and normalize a query vector into finite floats."""
    if isinstance(query, Vector):
        values = query.values
    else:
        if isinstance(query, (str, bytes, Mapping)):
            raise VectorValidationError(
                "Query vector must be a sequence of numbers"
            )

        try:
            raw_values = tuple(query)
        except TypeError as exc:
            raise VectorValidationError(
                "Query vector must be iterable"
            ) from exc

        if not raw_values:
            raise VectorValidationError("Query vector cannot be empty")

        if any(
            isinstance(value, bool) or not isinstance(value, Real)
            for value in raw_values
        ):
            raise VectorValidationError("Query vector values must be numeric")

        values = tuple(float(value) for value in raw_values)

        if not all(math.isfinite(value) for value in values):
            raise VectorValidationError("Query vector values must be finite")

    if metric == "cosine" and all(value == 0.0 for value in values):
        raise VectorValidationError(
            "Cosine distance is undefined for zero vectors"
        )

    return values
