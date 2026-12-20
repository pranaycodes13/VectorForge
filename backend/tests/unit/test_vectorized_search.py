import uuid
from types import SimpleNamespace

import numpy as np
import pytest

from app.core.distance import (
    cosine_distance,
    cosine_distances,
    euclidean_distance,
    euclidean_distances,
    manhattan_distance,
    manhattan_distances,
    prepare_cosine_query,
)
from app.core.exceptions import DimensionMismatchError, VectorValidationError
from app.core.vector import Vector
from app.indexing import BruteForceIndex
from app.services.search_service import VectorSearchService
from app.storage.repository import VectorRepository

_TENANT_ID = uuid.UUID("33333333-3333-3333-3333-333333333333")


class _StubSession:
    def __init__(self, batches: list[list[tuple[str, object]]], dim: int) -> None:
        self._batches = batches
        self._dim = dim
        self._idx = 0
        self.closed = False

    def begin(self):
        return self

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        return False

    def connection(self, *, execution_options=None):
        return SimpleNamespace()

    def execute(self, stmt):
        sql = str(stmt)
        if "FROM collections" in sql:
            col = SimpleNamespace(id=uuid.uuid4(), name="docs", dimension=self._dim)
            return SimpleNamespace(scalar_one_or_none=lambda: col)
        if self._idx < len(self._batches):
            rows = self._batches[self._idx]
            self._idx += 1
        else:
            rows = []
        return SimpleNamespace(all=lambda: rows)

    def close(self) -> None:
        self.closed = True


@pytest.mark.parametrize("dim", [128, 384, 768])
def test_vectorized_cosine_matches_scalar_across_dimensions(dim: int):
    rng = np.random.default_rng(42 + dim)
    query = rng.normal(0.0, 1.0, size=dim)
    matrix = rng.normal(0.0, 1.0, size=(35, dim))

    vec_dists = cosine_distances(query, matrix)
    scalar_dists = np.array(
        [cosine_distance(query.tolist(), row.tolist()) for row in matrix],
        dtype=np.float64,
    )

    assert vec_dists.dtype == np.float64
    assert np.all(np.isfinite(vec_dists))
    assert np.max(np.abs(vec_dists - scalar_dists)) <= 1e-13


def test_vectorized_identical_orthogonal_opposite_and_negative_components():
    query = [1.5, -2.0, 0.0, 4.0]
    candidates = [
        [1.5, -2.0, 0.0, 4.0],     # identical -> 0.0
        [0.0, 0.0, 5.0, 0.0],      # orthogonal -> 1.0
        [-1.5, 2.0, 0.0, -4.0],    # opposite -> 2.0
        [-3.0, -1.0, 2.0, 0.5],    # negative mix
    ]
    cos = cosine_distances(query, candidates)
    euc = euclidean_distances(query, candidates)
    man = manhattan_distances(query, candidates)

    assert cos[0] == pytest.approx(0.0, abs=1e-15)
    assert cos[1] == pytest.approx(1.0, abs=1e-15)
    assert cos[2] == pytest.approx(2.0, abs=1e-15)
    for i, row in enumerate(candidates):
        assert cos[i] == pytest.approx(cosine_distance(query, row), abs=1e-15)
        assert euc[i] == pytest.approx(euclidean_distance(query, row), abs=1e-14)
        assert man[i] == pytest.approx(manhattan_distance(query, row), abs=1e-14)


def test_vectorized_extreme_magnitudes_and_close_distances():
    query = [1e200, 1e200]
    candidates = [
        [1e200, 1e200],
        [-1e200, -1e200],
        [0.0, 1e200],
        [1e-200, 1e-200],
        [1e-200, 1e-200 + 1e-212],
    ]
    cos = cosine_distances(query, candidates)
    assert cos[0] == pytest.approx(0.0, abs=1e-15)
    assert cos[1] == pytest.approx(2.0, abs=1e-15)
    assert cos[2] == pytest.approx(1.0 - (1.0 / np.sqrt(2.0)), abs=1e-15)
    assert cos[3] == pytest.approx(0.0, abs=1e-15)
    assert np.all(np.isfinite(cos))

    # Close but distinct distances remain distinguishable
    q_close = [1.0, 0.0]
    close_batch = [[1.0, 1e-6], [1.0, 2e-6], [1.0, 0.0]]
    dists = cosine_distances(q_close, close_batch)
    assert dists[2] < dists[0] < dists[1]


def test_vectorized_zero_vector_and_invalid_inputs():
    with pytest.raises(VectorValidationError, match="zero vectors"):
        prepare_cosine_query([0.0, 0.0, 0.0])

    with pytest.raises(VectorValidationError, match="zero vectors"):
        cosine_distances([1.0, 2.0], [[1.0, 2.0], [0.0, 0.0]])

    # Euclidean and Manhattan permit zero vectors
    assert euclidean_distances([0.0, 0.0], [[3.0, 4.0]])[0] == pytest.approx(5.0)
    assert manhattan_distances([0.0, 0.0], [[3.0, 4.0]])[0] == pytest.approx(7.0)

    # Empty batch returns empty float64 array
    empty_cos = cosine_distances([1.0, 2.0], np.empty((0, 2), dtype=np.float64))
    assert empty_cos.shape == (0,)
    assert empty_cos.dtype == np.float64

    # Invalid dimensions
    with pytest.raises(DimensionMismatchError):
        cosine_distances([1.0, 2.0], [[1.0, 2.0, 3.0]])
    with pytest.raises(DimensionMismatchError):
        euclidean_distances([1.0, 2.0], np.ones((2, 3), dtype=np.float64))

    # Invalid numerical values (NaN, Inf, bool, string)
    for bad in (
        [[float("nan"), 1.0]],
        [[float("inf"), 1.0]],
        [[float("-inf"), 1.0]],
        [[True, 1.0]],
        np.array([[True, False]]),
    ):
        with pytest.raises(VectorValidationError):
            cosine_distances([1.0, 1.0], bad)


def test_repository_iter_vector_batches_rejects_malformed_and_mismatched():
    # Ragged/wrong-dimension candidate in DB batch
    bad_dim_session = _StubSession([[("v1", [1.0, 2.0, 3.0])]], dim=2)
    repo_dim = VectorRepository(bad_dim_session, tenant_id=_TENANT_ID)  # type: ignore[arg-type]
    with pytest.raises(DimensionMismatchError):
        list(repo_dim.iter_vector_batches("docs", batch_size=10))

    # Malformed non-sequence candidate in DB batch
    bad_type_session = _StubSession([[("v1", None)]], dim=2)
    repo_type = VectorRepository(bad_type_session, tenant_id=_TENANT_ID)  # type: ignore[arg-type]
    with pytest.raises(VectorValidationError):
        list(repo_type.iter_vector_batches("docs", batch_size=10))


def _make_stub_session_factory(
    sorted_vecs: list[Vector],
    batches: list[list[tuple[str, object]]],
):
    def _factory():
        class _FullStubSession(_StubSession):
            def execute(self, stmt):
                sql = str(stmt)
                if "FROM collections" in sql:
                    col = SimpleNamespace(
                        id=uuid.uuid4(), name="docs", dimension=2
                    )
                    return SimpleNamespace(scalar_one_or_none=lambda: col)
                if "metadata" in sql:
                    by_id = {v.id: v for v in sorted_vecs}
                    recs = [
                        SimpleNamespace(
                            vector_id=v.id,
                            values=list(v.values),
                            metadata_json=dict(v.metadata),
                        )
                        for v in sorted_vecs
                        if v.id in by_id
                    ]
                    return SimpleNamespace(
                        scalars=lambda: SimpleNamespace(all=lambda: recs)
                    )
                return super().execute(stmt)

        return _FullStubSession(batches, dim=2)

    return _factory


def test_vectorized_service_ties_duplicates_and_batch_boundary_invariance():
    # Equal-distance ties, duplicate contents with different IDs, across batch sizes
    vectors = [
        Vector("z_dup", (1.0, 0.0), {"i": 1}),
        Vector("a_dup", (1.0, 0.0), {"i": 2}),
        Vector("m_scale", (5.0, 0.0), {"i": 3}),   # collinear -> distance 0.0
        Vector("b_ortho", (0.0, 1.0), {"i": 4}),   # distance 1.0
        Vector("c_ortho", (0.0, -1.0), {"i": 5}),  # distance 1.0
        Vector("d_close", (1.0, 1e-7), {"i": 6}),
        Vector("e_close", (1.0, 2e-7), {"i": 7}),
        Vector("x_opp", (-1.0, 0.0), {"i": 8}),    # distance 2.0
    ]
    index = BruteForceIndex()
    index.add_many(vectors)
    query = [1.0, 0.0]

    class _BatchOnlyRepo:
        def __init__(self, session, tid):
            self._inner = VectorRepository(
                session, tenant_id=tid, autocommit=False
            )

        def get_collection(self, name: str):
            return self._inner.get_collection(name)

        def iter_vector_batches(self, collection_name: str, *, batch_size: int = 1000):
            return self._inner.iter_vector_batches(
                collection_name, batch_size=batch_size
            )

        def get_vectors_by_ids(self, collection_name: str, vector_ids):
            return self._inner.get_vectors_by_ids(collection_name, vector_ids)

    for k in (1, 2, 3, 5, 8, 20):
        expected = index.search(query, k=k, metric="cosine")
        for batch_size in (1, 2, 3, 5, 100):
            sorted_vecs = sorted(vectors, key=lambda v: v.id)
            batches = [
                [(v.id, list(v.values)) for v in sorted_vecs[i : i + batch_size]]
                for i in range(0, len(sorted_vecs), batch_size)
            ]
            service = VectorSearchService(
                _make_stub_session_factory(sorted_vecs, batches),  # type: ignore[arg-type]
                repository_factory=_BatchOnlyRepo,  # type: ignore[arg-type]
            )
            got = service.search(
                "docs",
                query,
                k=k,
                metric="cosine",
                tenant_id=_TENANT_ID,
                batch_size=batch_size,
            )
            assert [r.vector_id for r in got] == [r.vector_id for r in expected]
            assert len({r.vector_id for r in got}) == len(got)
            for g, e in zip(got, expected):
                assert g.distance == pytest.approx(e.distance, abs=1e-14)
