import inspect
from collections.abc import Iterable, Sequence

import numpy as np
import pytest

from app.core.distance import (
    cosine_distance,
    euclidean_distance,
    manhattan_distance,
)
from app.core.exceptions import (
    UnsupportedMetricError,
    VectorValidationError,
)
from app.core.vector import Vector
from app.indexing import BruteForceIndex, SearchResult, VectorIndex
from app.indexing.validation import (
    resolve_metric,
    validate_k,
    validate_query,
)


class _StructuralCustomIndex:
    """Minimal standalone index satisfying VectorIndex without inheritance."""

    def __init__(self) -> None:
        self._items: dict[str, Vector] = {}

    def add(self, vector: Vector) -> None:
        self._items[vector.id] = vector

    def add_many(self, vectors: Iterable[Vector]) -> None:
        for vector in vectors:
            self.add(vector)

    def remove(self, vector_id: str) -> None:
        del self._items[vector_id]

    def get(self, vector_id: str) -> Vector | None:
        return self._items.get(vector_id)

    def count(self) -> int:
        return len(self._items)

    def search(
        self,
        query: Sequence[float] | Vector,
        k: int = 5,
        metric: str = "cosine",
    ) -> list[SearchResult]:
        return []


class _IncompleteIndex:
    """Missing search method; must not satisfy VectorIndex."""

    def add(self, vector: Vector) -> None:
        pass

    def add_many(self, vectors: Iterable[Vector]) -> None:
        pass

    def remove(self, vector_id: str) -> None:
        pass

    def get(self, vector_id: str) -> Vector | None:
        return None

    def count(self) -> int:
        return 0


def test_brute_force_index_satisfies_vector_index_protocol():
    index = BruteForceIndex()

    assert isinstance(index, VectorIndex)
    assert not issubclass(VectorIndex, BruteForceIndex)


def test_structural_typing_does_not_require_inheritance():
    custom = _StructuralCustomIndex()
    incomplete = _IncompleteIndex()

    assert isinstance(custom, VectorIndex)
    assert not issubclass(_StructuralCustomIndex, BruteForceIndex)
    assert not isinstance(incomplete, VectorIndex)


@pytest.mark.parametrize(
    "method_name",
    ["add", "add_many", "remove", "get", "count", "search"],
)
def test_brute_force_signatures_match_vector_index_protocol(method_name):
    protocol_sig = inspect.signature(getattr(VectorIndex, method_name))
    impl_sig = inspect.signature(getattr(BruteForceIndex, method_name))

    assert list(impl_sig.parameters.keys()) == list(
        protocol_sig.parameters.keys()
    )
    assert impl_sig.return_annotation == protocol_sig.return_annotation

    for param_name, proto_param in protocol_sig.parameters.items():
        impl_param = impl_sig.parameters[param_name]
        assert impl_param.annotation == proto_param.annotation
        assert impl_param.default == proto_param.default


def test_validate_k_accepts_positive_integers():
    assert validate_k(1) == 1
    assert validate_k(5) == 5


@pytest.mark.parametrize("bad_k", [0, -1, -5, True, False, 1.5, "3", None])
def test_validate_k_rejects_invalid_values(bad_k):
    with pytest.raises(VectorValidationError):
        validate_k(bad_k)


@pytest.mark.parametrize(
    ("metric_name", "expected_fn"),
    [
        ("euclidean", euclidean_distance),
        ("manhattan", manhattan_distance),
        ("cosine", cosine_distance),
    ],
)
def test_resolve_metric_returns_expected_distance_function(
    metric_name, expected_fn
):
    assert resolve_metric(metric_name) is expected_fn


@pytest.mark.parametrize(
    "bad_metric", ["dot", "l2", "", None, 123, ["cosine"]]
)
def test_resolve_metric_rejects_unsupported_metrics(bad_metric):
    with pytest.raises(UnsupportedMetricError):
        resolve_metric(bad_metric)


def test_validate_query_normalizes_supported_inputs():
    assert validate_query([1, 2.5]) == (1.0, 2.5)
    assert validate_query(x for x in (3, 4)) == (3.0, 4.0)
    assert validate_query(np.array([5, 6])) == (5.0, 6.0)
    assert validate_query(Vector("q", (7, 8))) == (7.0, 8.0)


@pytest.mark.parametrize(
    "bad_query",
    [
        None,
        123,
        "123",
        b"123",
        {"x": 1.0},
        [],
        (),
        [True, 1.0],
        ["1.0", 2.0],
        [float("nan"), 1.0],
        [float("inf"), 1.0],
        [float("-inf"), 1.0],
    ],
)
def test_validate_query_rejects_malformed_inputs(bad_query):
    with pytest.raises(VectorValidationError):
        validate_query(bad_query)  # type: ignore[arg-type]


def test_deterministic_search_via_vector_index_protocol():
    def run_search(index: VectorIndex) -> list[SearchResult]:
        index.add_many(
            [
                Vector("z", (1.0, 0.0), {"order": 1}),
                Vector("a", (0.0, 1.0), {"order": 2}),
                Vector("m", (-1.0, 0.0), {"order": 3}),
            ]
        )
        return index.search([0.0, 0.0], k=3, metric="euclidean")

    results = run_search(BruteForceIndex())
    assert [r.vector_id for r in results] == ["a", "m", "z"]
    assert all(r.distance == pytest.approx(1.0) for r in results)


def test_validate_query_rejects_zero_vector_only_for_cosine():
    with pytest.raises(VectorValidationError):
        validate_query([0.0, 0.0], metric="cosine")

    with pytest.raises(VectorValidationError):
        validate_query(Vector("q", (0.0, -0.0)), metric="cosine")

    assert validate_query([0.0, 0.0], metric="euclidean") == (0.0, 0.0)
    assert validate_query([0.0, 0.0], metric="manhattan") == (0.0, 0.0)
