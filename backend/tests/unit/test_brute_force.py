import numpy as np
import pytest

from app.core.exceptions import (
    DimensionMismatchError,
    DuplicateVectorError,
    UnsupportedMetricError,
    VectorNotFoundError,
    VectorValidationError,
)
from app.core.vector import Vector
from app.indexing import BruteForceIndex, SearchResult


def test_add_and_get_preserves_original_vector():
    index = BruteForceIndex()
    vector = Vector("v1", (1.0, 2.0, 3.0), {"tag": "first"})

    index.add(vector)

    assert index.count() == 1
    retrieved = index.get("v1")
    assert retrieved is vector
    assert retrieved.metadata == {"tag": "first"}


def test_get_missing_or_non_string_returns_none():
    index = BruteForceIndex()
    index.add(Vector("v1", (1.0, 2.0)))

    assert index.get("missing") is None
    assert index.get(123) is None  # type: ignore[arg-type]


def test_add_rejects_non_vector_instance():
    index = BruteForceIndex()

    with pytest.raises(VectorValidationError):
        index.add([1.0, 2.0])  # type: ignore[arg-type]

    assert index.count() == 0


def test_add_rejects_duplicate_id_without_replacing():
    index = BruteForceIndex()
    original = Vector("v1", (1.0, 0.0), {"version": 1})
    replacement = Vector("v1", (0.0, 1.0), {"version": 2})

    index.add(original)

    with pytest.raises(DuplicateVectorError):
        index.add(replacement)

    assert index.count() == 1
    assert index.get("v1") is original
    assert index.get("v1").metadata == {"version": 1}


def test_add_rejects_dimension_mismatch():
    index = BruteForceIndex()
    index.add(Vector("v1", (1.0, 2.0)))

    with pytest.raises(DimensionMismatchError):
        index.add(Vector("v2", (1.0, 2.0, 3.0)))

    assert index.count() == 1
    assert index.get("v2") is None


def test_add_many_inserts_all_vectors():
    index = BruteForceIndex()
    vectors = [
        Vector("v1", (1.0, 0.0), {"label": "a"}),
        Vector("v2", (0.0, 1.0), {"label": "b"}),
        Vector("v3", (1.0, 1.0), {"label": "c"}),
    ]

    index.add_many(vectors)

    assert index.count() == 3
    assert index.get("v1") is vectors[0]
    assert index.get("v2") is vectors[1]
    assert index.get("v3") is vectors[2]


def test_add_many_empty_iterable_is_noop():
    index = BruteForceIndex()
    index.add_many([])

    assert index.count() == 0


@pytest.mark.parametrize("bad_input", [123, None, "abc", b"abc", {"v1": 1}])
def test_add_many_rejects_invalid_container(bad_input):
    index = BruteForceIndex()

    with pytest.raises(VectorValidationError):
        index.add_many(bad_input)  # type: ignore[arg-type]


def test_add_many_atomic_on_existing_duplicate_id():
    index = BruteForceIndex()
    existing = Vector("v1", (1.0, 0.0))
    index.add(existing)

    batch = [
        Vector("v2", (0.0, 1.0)),
        Vector("v1", (2.0, 0.0)),
    ]

    with pytest.raises(DuplicateVectorError):
        index.add_many(batch)

    assert index.count() == 1
    assert index.get("v1") is existing
    assert index.get("v2") is None


def test_add_many_atomic_on_internal_duplicate_id():
    index = BruteForceIndex()
    batch = [
        Vector("v1", (1.0, 0.0)),
        Vector("v1", (0.0, 1.0)),
    ]

    with pytest.raises(DuplicateVectorError):
        index.add_many(batch)

    assert index.count() == 0
    assert index.get("v1") is None


def test_add_many_atomic_on_dimension_mismatch_within_batch():
    index = BruteForceIndex()
    batch = [
        Vector("v1", (1.0, 0.0)),
        Vector("v2", (0.0, 1.0, 2.0)),
    ]

    with pytest.raises(DimensionMismatchError):
        index.add_many(batch)

    assert index.count() == 0
    assert index.get("v1") is None


def test_add_many_atomic_on_dimension_mismatch_with_index():
    index = BruteForceIndex()
    index.add(Vector("v1", (1.0, 0.0)))

    batch = [
        Vector("v2", (0.0, 1.0)),
        Vector("v3", (1.0, 2.0, 3.0)),
    ]

    with pytest.raises(DimensionMismatchError):
        index.add_many(batch)

    assert index.count() == 1
    assert index.get("v2") is None
    assert index.get("v3") is None


def test_add_many_atomic_on_invalid_item():
    index = BruteForceIndex()
    batch = [
        Vector("v1", (1.0, 0.0)),
        "not-a-vector",
    ]

    with pytest.raises(VectorValidationError):
        index.add_many(batch)  # type: ignore[list-item]

    assert index.count() == 0


def test_remove_deletes_vector_and_resets_dimension_when_empty():
    index = BruteForceIndex()
    index.add(Vector("v1", (1.0, 2.0)))
    index.add(Vector("v2", (3.0, 4.0)))

    index.remove("v1")
    assert index.count() == 1
    assert index.get("v1") is None

    index.remove("v2")
    assert index.count() == 0

    # Index is empty again, so vectors of a different dimension are allowed.
    new_vec = Vector("v3", (1.0, 2.0, 3.0))
    index.add(new_vec)
    assert index.get("v3") is new_vec


def test_remove_nonexistent_or_invalid_id_raises():
    index = BruteForceIndex()
    index.add(Vector("v1", (1.0, 2.0)))

    with pytest.raises(VectorNotFoundError):
        index.remove("missing")

    with pytest.raises(VectorNotFoundError):
        index.remove(123)  # type: ignore[arg-type]


def test_search_empty_index_returns_empty_list():
    index = BruteForceIndex()

    results = index.search([1.0, 2.0], k=5, metric="cosine")

    assert results == []


def test_search_top_k_and_fewer_than_k_results():
    index = BruteForceIndex()
    index.add_many(
        [
            Vector("v1", (0.0, 0.0), {"name": "origin"}),
            Vector("v2", (3.0, 4.0), {"name": "five"}),
            Vector("v3", (1.0, 0.0), {"name": "one"}),
        ]
    )

    top_two = index.search([0.0, 0.0], k=2, metric="euclidean")
    assert len(top_two) == 2
    assert [r.vector_id for r in top_two] == ["v1", "v3"]
    assert all(isinstance(r, SearchResult) for r in top_two)

    more_than_count = index.search([0.0, 0.0], k=10, metric="euclidean")
    assert len(more_than_count) == 3
    assert [r.vector_id for r in more_than_count] == ["v1", "v3", "v2"]


def test_search_euclidean_metric_and_metadata_preservation():
    index = BruteForceIndex()
    index.add_many(
        [
            Vector("far", (6.0, 8.0), {"tier": "far"}),
            Vector("near", (3.0, 4.0), {"tier": "near"}),
        ]
    )

    results = index.search([0.0, 0.0], k=2, metric="euclidean")

    assert results[0].vector_id == "near"
    assert results[0].distance == pytest.approx(5.0)
    assert results[0].metadata == {"tier": "near"}
    assert results[1].vector_id == "far"
    assert results[1].distance == pytest.approx(10.0)
    assert results[1].metadata == {"tier": "far"}

    with pytest.raises(TypeError):
        results[0].metadata["tier"] = "mutated"  # type: ignore[index]


def test_search_manhattan_metric():
    index = BruteForceIndex()
    index.add_many(
        [
            Vector("v1", (4.0, 6.0)),
            Vector("v2", (2.0, 3.0)),
        ]
    )

    results = index.search([1.0, 2.0], k=2, metric="manhattan")

    assert results[0].vector_id == "v2"
    assert results[0].distance == pytest.approx(2.0)
    assert results[1].vector_id == "v1"
    assert results[1].distance == pytest.approx(7.0)


def test_search_cosine_metric():
    index = BruteForceIndex()
    index.add_many(
        [
            Vector("opposite", (-1.0, 0.0)),
            Vector("orthogonal", (0.0, 1.0)),
            Vector("aligned", (2.0, 0.0)),
        ]
    )

    results = index.search([1.0, 0.0], k=3, metric="cosine")

    assert [r.vector_id for r in results] == [
        "aligned",
        "orthogonal",
        "opposite",
    ]
    assert results[0].distance == pytest.approx(0.0)
    assert results[1].distance == pytest.approx(1.0)
    assert results[2].distance == pytest.approx(2.0)


def test_search_deterministic_tie_ordering():
    index = BruteForceIndex()
    # Insert out of lexicographical ID order, all equidistant from origin.
    index.add_many(
        [
            Vector("c", (0.0, 1.0)),
            Vector("a", (1.0, 0.0)),
            Vector("b", (-1.0, 0.0)),
        ]
    )

    results = index.search([0.0, 0.0], k=3, metric="euclidean")

    assert [r.vector_id for r in results] == ["a", "b", "c"]
    assert all(r.distance == pytest.approx(1.0) for r in results)


def test_search_accepts_vector_and_numpy_array_queries():
    index = BruteForceIndex()
    index.add_many(
        [
            Vector("v1", (1.0, 0.0)),
            Vector("v2", (0.0, 1.0)),
        ]
    )

    vec_results = index.search(Vector("q", (1.0, 0.0)), k=1, metric="cosine")
    np_results = index.search(np.array([0.0, 1.0]), k=1, metric="cosine")

    assert vec_results[0].vector_id == "v1"
    assert np_results[0].vector_id == "v2"


def test_search_dimension_mismatch():
    index = BruteForceIndex()
    index.add(Vector("v1", (1.0, 2.0, 3.0)))

    with pytest.raises(DimensionMismatchError):
        index.search([1.0, 2.0], k=1, metric="euclidean")


@pytest.mark.parametrize("bad_k", [0, -1, -10, True, False, 1.5, "2", None])
def test_search_invalid_k_rejected(bad_k):
    index = BruteForceIndex()
    index.add(Vector("v1", (1.0, 2.0)))

    with pytest.raises(VectorValidationError):
        index.search([1.0, 2.0], k=bad_k, metric="euclidean")  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "bad_metric", ["dot", "l2", "", None, 123, ["cosine"]]
)
def test_search_unsupported_metric_rejected(bad_metric):
    index = BruteForceIndex()
    index.add(Vector("v1", (1.0, 2.0)))

    with pytest.raises(UnsupportedMetricError):
        index.search([1.0, 2.0], k=1, metric=bad_metric)  # type: ignore[arg-type]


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
def test_search_invalid_query_rejected(bad_query):
    index = BruteForceIndex()
    index.add(Vector("v1", (1.0, 2.0)))

    with pytest.raises(VectorValidationError):
        index.search(bad_query, k=1, metric="euclidean")  # type: ignore[arg-type]


def test_search_cosine_zero_query_rejected_when_non_empty():
    index = BruteForceIndex()
    index.add(Vector("v1", (1.0, 2.0)))

    with pytest.raises(VectorValidationError):
        index.search([0.0, 0.0], k=1, metric="cosine")


def test_search_cosine_zero_query_rejected_when_empty():
    index = BruteForceIndex()

    with pytest.raises(VectorValidationError):
        index.search([0.0, 0.0], k=1, metric="cosine")

    with pytest.raises(VectorValidationError):
        index.search(Vector("q", (0.0, 0.0)), k=1, metric="cosine")

    assert index.search([0.0, 0.0], k=1, metric="euclidean") == []
    assert index.search([0.0, 0.0], k=1, metric="manhattan") == []
