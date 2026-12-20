import heapq
import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy.exc import OperationalError

import app.services.search_service as search_service_module
from app.core.exceptions import (
    CollectionNotFoundError,
    CollectionValidationError,
    DimensionMismatchError,
    StorageError,
    UnsupportedMetricError,
    VectorValidationError,
)
from app.core.vector import Vector
from app.indexing import BruteForceIndex, SearchResult
from app.services import VectorSearchService

_TENANT_ID = uuid.UUID("22222222-2222-2222-2222-222222222222")


class _FakeTransaction:
    def __init__(self, session: "_FakeSession") -> None:
        self._session = session

    def __enter__(self):
        self._session.events.append("begin")
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        if exc_type is None:
            self._session.events.append("commit")
        else:
            self._session.events.append("rollback")
        return False


class _FakeSession:
    def __init__(self) -> None:
        self.events: list[str] = []
        self.execution_options: list[dict[str, object]] = []
        self.closed = False

    def begin(self) -> _FakeTransaction:
        return _FakeTransaction(self)

    def connection(self, *, execution_options=None):
        self.execution_options.append(dict(execution_options or {}))
        self.events.append("connection")
        return SimpleNamespace()

    def close(self) -> None:
        self.closed = True
        self.events.append("close")


class _FakeRepository:
    def __init__(
        self,
        session: _FakeSession,
        collections: dict[str, int],
        vectors_by_collection: dict[str, list[Vector]],
        *,
        tenant_id: uuid.UUID = _TENANT_ID,
        reverse_hydration: bool = False,
    ) -> None:
        self._session = session
        self._tenant_id = tenant_id
        self._collections = collections
        self._vectors_by_collection = vectors_by_collection
        self._reverse_hydration = reverse_hydration
        self.hydrated_batches: list[list[str]] = []
        self.list_vectors_called = False
        self.iter_batch_sizes: list[int] = []

    def get_collection(self, name: str):
        self._session.events.append("get_collection")
        dim = self._collections.get(name)
        if dim is None:
            return None
        return SimpleNamespace(name=name, dimension=dim)

    def list_vectors(self, collection_name: str):
        self.list_vectors_called = True
        return list(self._vectors_by_collection[collection_name])

    def iter_vector_values(
        self,
        collection_name: str,
        *,
        batch_size: int = 1000,
    ):
        self._session.events.append("iter_vector_values")
        self.iter_batch_sizes.append(batch_size)
        vectors = self._vectors_by_collection[collection_name]

        def _gen():
            for vector in sorted(vectors, key=lambda v: v.id):
                yield (vector.id, vector.values)

        return _gen()

    def get_vectors_by_ids(self, collection_name: str, vector_ids):
        self._session.events.append("get_vectors_by_ids")
        ids_list = list(vector_ids)
        self.hydrated_batches.append(ids_list)
        by_id = {v.id: v for v in self._vectors_by_collection[collection_name]}
        selected = [by_id[vid] for vid in ids_list if vid in by_id]
        if self._reverse_hydration:
            selected.reverse()
        return selected


def _make_service(
    collections: dict[str, int],
    vectors_by_collection: dict[str, list[Vector]],
    *,
    reverse_hydration: bool = False,
):
    sessions: list[_FakeSession] = []
    repos: list[_FakeRepository] = []

    def session_factory():
        session = _FakeSession()
        sessions.append(session)
        return session

    def repo_factory(session: _FakeSession, tenant_id: uuid.UUID):
        repo = _FakeRepository(
            session,
            collections,
            vectors_by_collection,
            tenant_id=tenant_id,
            reverse_hydration=reverse_hydration,
        )
        repos.append(repo)
        return repo

    service = VectorSearchService(
        session_factory,
        repository_factory=repo_factory,  # type: ignore[arg-type]
    )
    return service, sessions, repos


def test_service_validates_inputs_before_opening_session():
    service, sessions, _ = _make_service({"docs": 2}, {"docs": []})

    with pytest.raises(TypeError):
        service.search("docs", [1.0, 2.0])  # type: ignore[call-arg]

    for bad_tenant in (None, "not-a-uuid", 42):
        with pytest.raises(CollectionValidationError):
            service.search("docs", [1.0, 2.0], tenant_id=bad_tenant)  # type: ignore[arg-type]

    for bad_name in ("", "   ", 123, None):
        with pytest.raises(CollectionValidationError):
            service.search(bad_name, [1.0, 2.0], tenant_id=_TENANT_ID)  # type: ignore[arg-type]

    for bad_k in (0, -1, True, False, 1.5, "2", None):
        with pytest.raises(VectorValidationError):
            service.search("docs", [1.0, 2.0], k=bad_k, tenant_id=_TENANT_ID)  # type: ignore[arg-type]

    for bad_metric in ("dot", "", None, 123):
        with pytest.raises(UnsupportedMetricError):
            service.search("docs", [1.0, 2.0], metric=bad_metric, tenant_id=_TENANT_ID)  # type: ignore[arg-type]

    for bad_query in ([], None, 123, "abc", [True, 1.0], [float("nan"), 1.0]):
        with pytest.raises(VectorValidationError):
            service.search("docs", bad_query, tenant_id=_TENANT_ID)  # type: ignore[arg-type]

    with pytest.raises(VectorValidationError):
        service.search("docs", [0.0, 0.0], metric="cosine", tenant_id=_TENANT_ID)

    for bad_batch in (0, -5, True, False, 1.5, "10", None):
        with pytest.raises(VectorValidationError):
            service.search(
                "docs",
                [1.0, 2.0],
                tenant_id=_TENANT_ID,
                batch_size=bad_batch,  # type: ignore[arg-type]
            )

    assert sessions == []


def test_service_sets_repeatable_read_before_first_query_and_closes():
    vectors = [Vector("v1", (1.0, 0.0), {"tag": "x"})]
    service, sessions, repos = _make_service({"docs": 2}, {"docs": vectors})

    results = service.search(
        "docs",
        [1.0, 0.0],
        k=1,
        metric="cosine",
        tenant_id=_TENANT_ID,
        batch_size=25,
    )

    assert len(results) == 1
    assert repos[0]._tenant_id == _TENANT_ID
    session = sessions[0]
    assert session.closed is True
    assert session.execution_options == [{"isolation_level": "REPEATABLE READ"}]
    assert session.events == [
        "begin",
        "connection",
        "get_collection",
        "iter_vector_values",
        "get_vectors_by_ids",
        "commit",
        "close",
    ]
    assert repos[0].iter_batch_sizes == [25]
    assert repos[0].list_vectors_called is False


def test_service_missing_collection_and_dimension_mismatch_close_session():
    service, sessions, _ = _make_service({"empty": 3}, {"empty": []})

    with pytest.raises(CollectionNotFoundError):
        service.search("missing", [1.0, 2.0, 3.0], tenant_id=_TENANT_ID)

    with pytest.raises(DimensionMismatchError):
        service.search("empty", [1.0, 2.0], tenant_id=_TENANT_ID)

    assert len(sessions) == 2
    assert all(s.closed for s in sessions)
    assert all("rollback" in s.events for s in sessions)


def test_service_empty_collection_returns_empty_without_hydration():
    service, _, repos = _make_service({"empty": 2}, {"empty": []})

    results = service.search(
        "empty", [1.0, 2.0], k=5, metric="euclidean", tenant_id=_TENANT_ID
    )

    assert results == []
    assert repos[0].hydrated_batches == []


@pytest.mark.parametrize("metric", ["cosine", "euclidean", "manhattan"])
def test_service_matches_brute_force_across_metrics_and_k(metric):
    import numpy as np

    vectors = [
        Vector("v1", (1.0, 0.0), {"idx": 1}),
        Vector("v2", (0.0, 1.0), {"idx": 2}),
        Vector("v3", (2.0, 2.0), {"idx": 3}),
        Vector("v4", (-1.0, 0.0), {"idx": 4}),
    ]
    index = BruteForceIndex()
    index.add_many(vectors)
    query = [1.0, 0.2]
    f32_query = [float(np.float32(v)) for v in query]

    for k in (1, 2, 4, 10):
        service, _, repos = _make_service({"docs": 2}, {"docs": vectors})
        actual = service.search(
            "docs", query, k=k, metric=metric, tenant_id=_TENANT_ID
        )
        expected = index.search(f32_query, k=k, metric=metric)

        assert actual == expected
        assert [r.vector_id for r in actual] == [r.vector_id for r in expected]
        assert repos[0].hydrated_batches == [[r.vector_id for r in expected]]


def test_service_deterministic_tie_breaking_and_hydration_order():
    vectors = [
        Vector("d", (0.0, 1.0), {"name": "d"}),
        Vector("b", (1.0, 0.0), {"name": "b"}),
        Vector("a", (-1.0, 0.0), {"name": "a"}),
        Vector("c", (0.0, -1.0), {"name": "c"}),
        Vector("far", (5.0, 5.0), {"name": "far"}),
    ]
    # Simulate DB returning hydrated vectors in reverse order!
    service, _, repos = _make_service(
        {"ties": 2},
        {"ties": vectors},
        reverse_hydration=True,
    )

    results = service.search(
        "ties", [0.0, 0.0], k=2, metric="euclidean", tenant_id=_TENANT_ID
    )

    assert [r.vector_id for r in results] == ["a", "b"]
    assert all(isinstance(r, SearchResult) for r in results)
    assert [r.metadata["name"] for r in results] == ["a", "b"]
    # Hydrated ONLY winning 2 IDs, not all 5!
    assert repos[0].hydrated_batches == [["a", "b"]]


def test_service_heap_never_exceeds_k(monkeypatch):
    vectors = [
        Vector(f"v{i:02d}", (float(i), 0.0)) for i in range(20, 0, -1)
    ]
    service, _, _ = _make_service({"docs": 2}, {"docs": vectors})

    max_heap_len = 0
    orig_push = heapq.heappush
    orig_replace = heapq.heapreplace

    def tracked_push(heap, item):
        nonlocal max_heap_len
        orig_push(heap, item)
        max_heap_len = max(max_heap_len, len(heap))

    def tracked_replace(heap, item):
        nonlocal max_heap_len
        orig_replace(heap, item)
        max_heap_len = max(max_heap_len, len(heap))

    monkeypatch.setattr(heapq, "heappush", tracked_push)
    monkeypatch.setattr(heapq, "heapreplace", tracked_replace)

    results = service.search(
        "docs", [0.0, 0.0], k=3, metric="euclidean", tenant_id=_TENANT_ID
    )

    assert [r.vector_id for r in results] == ["v01", "v02", "v03"]
    assert max_heap_len == 3


def test_service_translates_sqlalchemy_errors_and_cleans_up():
    vectors = [Vector("v1", (1.0, 0.0), {"tag": "a"})]

    # 1. Failure during session.begin()
    begin_session = _FakeSession()

    def failing_begin():
        raise OperationalError("BEGIN", {}, Exception("begin failed"))

    begin_session.begin = failing_begin  # type: ignore[method-assign]
    svc_begin = VectorSearchService(lambda: begin_session)
    with pytest.raises(StorageError) as exc_begin:
        svc_begin.search("docs", [1.0, 0.0], tenant_id=_TENANT_ID)
    assert isinstance(exc_begin.value.__cause__, OperationalError)
    assert begin_session.closed is True
    assert "commit" not in begin_session.events

    # 2. Failure during session.connection(execution_options=...)
    conn_session = _FakeSession()

    def failing_connection(*, execution_options=None):
        raise OperationalError("SET ISOLATION", {}, Exception("conn failed"))

    conn_session.connection = failing_connection  # type: ignore[method-assign]
    svc_conn = VectorSearchService(lambda: conn_session)
    with pytest.raises(StorageError) as exc_conn:
        svc_conn.search("docs", [1.0, 0.0], tenant_id=_TENANT_ID)
    assert isinstance(exc_conn.value.__cause__, OperationalError)
    assert conn_session.closed is True
    assert "rollback" in conn_session.events
    assert "commit" not in conn_session.events

    # 3. Failure during streaming (raw SQLAlchemyError)
    stream_session = _FakeSession()
    stream_repo = _FakeRepository(stream_session, {"docs": 2}, {"docs": vectors})

    def failing_stream(_name, *, batch_size=1000):
        def _gen():
            raise OperationalError("SELECT", {}, Exception("stream failed"))
            yield  # pragma: no cover

        return _gen()

    stream_repo.iter_vector_values = failing_stream  # type: ignore[method-assign]
    svc_stream = VectorSearchService(
        lambda: stream_session,
        repository_factory=lambda _s, _tid: stream_repo,  # type: ignore[arg-type]
    )
    with pytest.raises(StorageError) as exc_stream:
        svc_stream.search("docs", [1.0, 0.0], tenant_id=_TENANT_ID)
    assert isinstance(exc_stream.value.__cause__, OperationalError)
    assert stream_session.closed is True
    assert "rollback" in stream_session.events
    assert "commit" not in stream_session.events

    # 4. Failure during hydration (StorageError already translated by repo)
    hydrate_session = _FakeSession()
    hydrate_repo = _FakeRepository(
        hydrate_session, {"docs": 2}, {"docs": vectors}
    )
    orig_exc = OperationalError("SELECT", {}, Exception("hydrate failed"))

    def failing_hydrate(_name, _ids):
        raise StorageError("Failed to hydrate vectors") from orig_exc

    hydrate_repo.get_vectors_by_ids = failing_hydrate  # type: ignore[method-assign]
    svc_hydrate = VectorSearchService(
        lambda: hydrate_session,
        repository_factory=lambda _s, _tid: hydrate_repo,  # type: ignore[arg-type]
    )
    with pytest.raises(StorageError) as exc_hydrate:
        svc_hydrate.search("docs", [1.0, 0.0], tenant_id=_TENANT_ID)
    # Must NOT double-wrap StorageError
    assert exc_hydrate.value.__cause__ is orig_exc
    assert hydrate_session.closed is True
    assert "rollback" in hydrate_session.events
    assert "commit" not in hydrate_session.events


def test_service_default_session_factory_resolution(monkeypatch):
    fake_session = _FakeSession()
    fake_repo = _FakeRepository(
        fake_session,
        {"docs": 2},
        {"docs": [Vector("v1", (1.0, 0.0), {"ok": True})]},
    )

    monkeypatch.setattr(
        search_service_module,
        "get_default_session_factory",
        lambda: lambda: fake_session,
    )

    service = VectorSearchService(
        repository_factory=lambda _s, _tid: fake_repo,  # type: ignore[arg-type]
    )
    results = service.search("docs", [1.0, 0.0], k=1, tenant_id=_TENANT_ID)

    assert len(results) == 1
    assert results[0].vector_id == "v1"
    assert fake_session.closed is True
