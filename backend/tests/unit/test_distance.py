
import pytest

from app.core.distance import (
    cosine_distance,
    euclidean_distance,
    manhattan_distance,
)
from app.core.exceptions import (
    DimensionMismatchError,
    VectorValidationError,
)


def test_euclidean_distance():
    assert euclidean_distance(
        [0, 0], [3, 4]
    ) == pytest.approx(5.0)


def test_manhattan_distance():
    assert manhattan_distance(
        [1, 2], [4, 6]
    ) == pytest.approx(7.0)


def test_cosine_identical_vectors():
    assert cosine_distance(
        [1, 0], [1, 0]
    ) == pytest.approx(0.0)


def test_cosine_orthogonal_vectors():
    assert cosine_distance(
        [1, 0], [0, 1]
    ) == pytest.approx(1.0)


def test_cosine_opposite_vectors():
    assert cosine_distance(
        [1, 0], [-1, 0]
    ) == pytest.approx(2.0)


def test_dimension_mismatch():
    with pytest.raises(DimensionMismatchError):
        euclidean_distance([1, 2], [1])


def test_empty_vectors():
    with pytest.raises(VectorValidationError):
        cosine_distance([], [])


def test_zero_vector_cosine():
    with pytest.raises(VectorValidationError):
        cosine_distance([0, 0], [1, 1])


def test_nan_rejected():
    with pytest.raises(VectorValidationError):
        euclidean_distance([float("nan")], [1])


def test_boolean_rejected():
    with pytest.raises(VectorValidationError):
        manhattan_distance([True], [1])


def test_cosine_large_magnitude_vectors_are_numerically_stable():
    assert cosine_distance([1e200, 1e200], [1e200, 1e200]) == pytest.approx(0.0)
    assert cosine_distance([1e200, 1e200], [-1e200, -1e200]) == pytest.approx(2.0)
    assert cosine_distance([1e200, 0.0], [0.0, 1e200]) == pytest.approx(1.0)


def test_cosine_small_magnitude_and_mixed_scale_vectors():
    assert cosine_distance([1e-200, 1e-200], [1e-200, 1e-200]) == pytest.approx(0.0)
    assert cosine_distance([1e-200, 1e-200], [-1e-200, -1e-200]) == pytest.approx(2.0)
    assert cosine_distance([1e-200, 2e-200], [1e200, 2e200]) == pytest.approx(0.0)
