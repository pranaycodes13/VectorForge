from types import MappingProxyType

import pytest
from sqlalchemy import Engine, event, text
from sqlalchemy.orm import Session, sessionmaker

from app.core.exceptions import (
    CollectionNotFoundError,
    DimensionMismatchError,
    UnsupportedMetricError,
    VectorValidationError,
)
from app.core.vector import Vector
from app.database.models import TenantRecord
from app.indexing import BruteForceIndex, SearchResult
from app.services import VectorSearchService
from app.storage.repository import VectorRepository


def test_persist_in_one_session_and_search_across_metrics(
    pg_session_factory: sessionmaker[Session],
    pg_tenant: TenantRecord,
):
    vectors = [
        Vector("v1", (1.0, 0.0, 0.0), {"topic": "alpha"}),
        Vector("v2", (0.0, 1.0, 0.0), {"topic": "beta"}),
        Vector("v3", (2.0, 1.0, 0.0), {"topic": "gamma"}),
        Vector("v4", (-1.0, 0.0, 0.0), {"topic": "delta"}),
    ]
    index = BruteForceIndex()
    index.add_many(vectors)

    with pg_session_factory() as session:
        repo = VectorRepository(session, tenant_id=pg_tenant.id)
        repo.create_collection("docs", 3)
        repo.add_vectors("docs", vectors)

    service = VectorSearchService(pg_session_factory)
    query = [1.0, 0.5, 0.0]

    for metric in ("cosine", "euclidean", "manhattan"):
        actual = service.search(
            "docs", query, k=3, metric=metric, tenant_id=pg_tenant.id
        )
        expected = index.search(query, k=3, metric=metric)
        assert [r.vector_id for r in actual] == [r.vector_id for r in expected]
        for got, exp in zip(actual, expected):
            assert isinstance(got, SearchResult)
            assert got.distance == pytest.approx(exp.distance)
            assert got.metadata == exp.metadata
            assert isinstance(got.metadata, MappingProxyType)


def test_search_deterministic_ties_k_variants_and_batches(
    pg_engine: Engine,
    pg_session_factory: sessionmaker[Session],
    pg_tenant: TenantRecord,
):
    vectors = [
        Vector("d", (0.0, 1.0), {"rank": 4}),
        Vector("b", (1.0, 0.0), {"rank": 2}),
        Vector("a", (-1.0, 0.0), {"rank": 1}),
        Vector("c", (0.0, -1.0), {"rank": 3}),
        Vector("e", (3.0, 4.0), {"rank": 5}),
        Vector("f", (6.0, 8.0), {"rank": 6}),
        Vector("g", (9.0, 12.0), {"rank": 7}),
    ]
    index = BruteForceIndex()
    index.add_many(vectors)

    with pg_session_factory() as session:
        repo = VectorRepository(session, tenant_id=pg_tenant.id)
        repo.create_collection("batched", 2)
        repo.add_vectors("batched", vectors)

    service = VectorSearchService(pg_session_factory)

    executed_sql: list[str] = []

    def _capture_sql(
        _conn, _cursor, statement, _parameters, _context, _executemany
    ):
        executed_sql.append(statement)

    event.listen(pg_engine, "before_cursor_execute", _capture_sql)
    try:
        # k < N with batch_size=2 across 7 vectors
        small_k = service.search(
            "batched",
            [0.0, 0.0],
            k=2,
            metric="euclidean",
            tenant_id=pg_tenant.id,
            batch_size=2,
        )
    finally:
        event.remove(pg_engine, "before_cursor_execute", _capture_sql)

    assert small_k == index.search([0.0, 0.0], k=2, metric="euclidean")
    assert [r.vector_id for r in small_k] == ["a", "b"]

    vector_queries = [sql for sql in executed_sql if "FROM vectors" in sql]
    # Single PostgreSQL Top-K CTE + winner-only metadata join, plus count_vectors.
    assert len(vector_queries) == 2
    cte_queries = [q for q in vector_queries if "WITH topk AS" in q]
    assert len(cte_queries) == 1
    assert "LIMIT" in cte_queries[0]
    assert 'COLLATE "C"' in cte_queries[0]
    assert "vectors.values" in cte_queries[0]
    assert "SELECT count(*)" in vector_queries[1]

    # k == N and k > N
    equal_k = service.search(
        "batched",
        [0.0, 0.0],
        k=7,
        metric="euclidean",
        tenant_id=pg_tenant.id,
        batch_size=2,
    )
    large_k = service.search(
        "batched",
        [0.0, 0.0],
        k=20,
        metric="euclidean",
        tenant_id=pg_tenant.id,
        batch_size=2,
    )
    assert equal_k == index.search([0.0, 0.0], k=7, metric="euclidean")
    assert large_k == index.search([0.0, 0.0], k=20, metric="euclidean")


def test_deleted_vectors_disappear_and_search_does_not_mutate_db(
    pg_session_factory: sessionmaker[Session],
    pg_tenant: TenantRecord,
):
    with pg_session_factory() as session:
        repo = VectorRepository(session, tenant_id=pg_tenant.id)
        repo.create_collection("mutable", 2)
        repo.add_vectors(
            "mutable",
            [
                Vector("v1", (1.0, 0.0), {"keep": False}),
                Vector("v2", (2.0, 0.0), {"keep": True}),
                Vector("v3", (5.0, 0.0), {"keep": True}),
            ],
        )

    service = VectorSearchService(pg_session_factory)
    before = service.search(
        "mutable", [0.0, 0.0], k=3, metric="euclidean", tenant_id=pg_tenant.id
    )
    assert [r.vector_id for r in before] == ["v1", "v2", "v3"]

    with pg_session_factory() as session:
        VectorRepository(session, tenant_id=pg_tenant.id).delete_vector(
            "mutable", "v1"
        )

    after = service.search(
        "mutable", [0.0, 0.0], k=3, metric="euclidean", tenant_id=pg_tenant.id
    )
    assert [r.vector_id for r in after] == ["v2", "v3"]

    # Confirm read-only searches left persisted counts and data untouched.
    with pg_session_factory() as session:
        repo = VectorRepository(session, tenant_id=pg_tenant.id)
        assert repo.count_vectors("mutable") == 2
        assert [v.id for v in repo.list_vectors("mutable")] == ["v2", "v3"]


def test_empty_and_populated_validation_parity(
    pg_session_factory: sessionmaker[Session],
    pg_tenant: TenantRecord,
):
    with pg_session_factory() as session:
        repo = VectorRepository(session, tenant_id=pg_tenant.id)
        repo.create_collection("empty_3d", 3)
        repo.create_collection("pop_2d", 2)
        repo.add_vector("pop_2d", Vector("v1", (1.0, 2.0)))

    service = VectorSearchService(pg_session_factory)

    # Empty collection: matching dim returns [], wrong dim raises DimensionMismatchError
    assert (
        service.search(
            "empty_3d", [1.0, 2.0, 3.0], k=5, tenant_id=pg_tenant.id
        )
        == []
    )
    assert (
        service.search(
            "empty_3d",
            [0.0, 0.0, 0.0],
            k=5,
            metric="euclidean",
            tenant_id=pg_tenant.id,
        )
        == []
    )
    assert (
        service.search(
            "empty_3d",
            [0.0, 0.0, 0.0],
            k=5,
            metric="manhattan",
            tenant_id=pg_tenant.id,
        )
        == []
    )
    with pytest.raises(VectorValidationError):
        service.search(
            "empty_3d",
            [0.0, 0.0, 0.0],
            k=5,
            metric="cosine",
            tenant_id=pg_tenant.id,
        )
    with pytest.raises(DimensionMismatchError):
        service.search("empty_3d", [1.0, 2.0], k=5, tenant_id=pg_tenant.id)

    # Missing collection
    with pytest.raises(CollectionNotFoundError):
        service.search("missing", [1.0, 2.0], tenant_id=pg_tenant.id)

    # Populated dimension mismatch
    with pytest.raises(DimensionMismatchError):
        service.search("pop_2d", [1.0, 2.0, 3.0], tenant_id=pg_tenant.id)

    # Cosine zero-vector behavior matches BruteForceIndex
    with pytest.raises(VectorValidationError):
        service.search(
            "pop_2d", [0.0, 0.0], metric="cosine", tenant_id=pg_tenant.id
        )

    # Invalid k, metric, query
    with pytest.raises(VectorValidationError):
        service.search("pop_2d", [1.0, 2.0], k=0, tenant_id=pg_tenant.id)
    with pytest.raises(VectorValidationError):
        service.search("pop_2d", [1.0, 2.0], k=True, tenant_id=pg_tenant.id)
    with pytest.raises(UnsupportedMetricError):
        service.search("pop_2d", [1.0, 2.0], metric="dot", tenant_id=pg_tenant.id)
    with pytest.raises(VectorValidationError):
        service.search(
            "pop_2d", [float("nan"), 1.0], tenant_id=pg_tenant.id
        )


def test_repeatable_read_isolation_and_single_transaction_across_phases(
    pg_session_factory: sessionmaker[Session],
    pg_tenant: TenantRecord,
):
    with pg_session_factory() as session:
        repo = VectorRepository(session, tenant_id=pg_tenant.id)
        repo.create_collection("isolated", 2)
        repo.add_vectors(
            "isolated",
            [
                Vector("v1", (1.0, 0.0), {"phase": "initial"}),
                Vector("v2", (2.0, 0.0), {"phase": "initial"}),
            ],
        )

    observed_isolation: list[str] = []
    observed_txids: list[int] = []

    class _SpyRepository(VectorRepository):
        def get_collection(self, name: str):
            iso = self._session.execute(
                text("SHOW transaction_isolation")
            ).scalar_one()
            observed_isolation.append(iso)
            txid = self._session.execute(
                text("SELECT txid_current()")
            ).scalar_one()
            observed_txids.append(int(txid))
            return super().get_collection(name)

        def search_vectors(
            self,
            collection_name: str,
            query,
            *,
            k: int = 5,
            metric: str = "cosine",
            collection=None,
        ):
            # Force the REPEATABLE READ snapshot to be active via get_collection +
            # txid_current(), then commit a closer vector externally before query!
            txid = self._session.execute(
                text("SELECT txid_current()")
            ).scalar_one()
            observed_txids.append(int(txid))

            with pg_session_factory() as other_session:
                VectorRepository(
                    other_session, tenant_id=pg_tenant.id
                ).add_vector(
                    collection_name,
                    Vector("concurrent_closer", (0.0, 0.0), {"phase": "late"}),
                )

            return super().search_vectors(
                collection_name,
                query,
                k=k,
                metric=metric,
                collection=collection,
            )

    service = VectorSearchService(
        pg_session_factory,
        repository_factory=lambda s, tid: _SpyRepository(
            s, tenant_id=tid, autocommit=False
        ),
    )

    results = service.search(
        "isolated",
        [0.0, 0.0],
        k=2,
        metric="euclidean",
        tenant_id=pg_tenant.id,
        batch_size=1,
    )

    assert observed_isolation == ["repeatable read"]
    # Both phases share the exact same PostgreSQL transaction ID.
    assert len(observed_txids) == 2
    assert len(set(observed_txids)) == 1
    # Ongoing REPEATABLE READ search does NOT see concurrently committed row.
    assert [r.vector_id for r in results] == ["v1", "v2"]

    # A subsequent search starts a new snapshot and DOES see the committed row.
    next_results = VectorSearchService(pg_session_factory).search(
        "isolated",
        [0.0, 0.0],
        k=3,
        metric="euclidean",
        tenant_id=pg_tenant.id,
    )
    assert [r.vector_id for r in next_results] == [
        "concurrent_closer",
        "v1",
        "v2",
    ]


def test_repeatable_read_concurrent_delete_during_search(
    pg_session_factory: sessionmaker[Session],
    pg_tenant: TenantRecord,
):
    with pg_session_factory() as session:
        repo = VectorRepository(session, tenant_id=pg_tenant.id)
        repo.create_collection("concurrent_del", 2)
        repo.add_vectors(
            "concurrent_del",
            [
                Vector("v1", (1.0, 0.0), {"status": "deleted-mid-search"}),
                Vector("v2", (2.0, 0.0), {"status": "kept"}),
                Vector("v3", (3.0, 0.0), {"status": "kept"}),
                Vector("v4", (4.0, 0.0), {"status": "kept"}),
                Vector("v5", (5.0, 0.0), {"status": "kept"}),
                Vector("v6", (6.0, 0.0), {"status": "kept"}),
            ],
        )

    observed_isolation: list[str] = []
    observed_txids: list[int] = []

    class _DeleteMidSearchRepo(VectorRepository):
        def get_collection(self, name: str):
            iso = self._session.execute(
                text("SHOW transaction_isolation")
            ).scalar_one()
            observed_isolation.append(iso)
            txid = self._session.execute(
                text("SELECT txid_current()")
            ).scalar_one()
            observed_txids.append(int(txid))
            return super().get_collection(name)

        def search_vectors(
            self,
            collection_name: str,
            query,
            *,
            k: int = 5,
            metric: str = "cosine",
            collection=None,
        ):
            txid = self._session.execute(
                text("SELECT txid_current()")
            ).scalar_one()
            observed_txids.append(int(txid))

            with pg_session_factory() as other_session:
                VectorRepository(
                    other_session, tenant_id=pg_tenant.id
                ).delete_vector(collection_name, "v1")

            return super().search_vectors(
                collection_name,
                query,
                k=k,
                metric=metric,
                collection=collection,
            )

    service = VectorSearchService(
        pg_session_factory,
        repository_factory=lambda s, tid: _DeleteMidSearchRepo(
            s, tenant_id=tid, autocommit=False
        ),
    )

    in_flight_results = service.search(
        "concurrent_del",
        [0.0, 0.0],
        k=2,
        metric="euclidean",
        tenant_id=pg_tenant.id,
        batch_size=2,
    )

    assert observed_isolation == ["repeatable read"]
    assert len(observed_txids) == 2
    assert len(set(observed_txids)) == 1
    assert [r.vector_id for r in in_flight_results] == ["v1", "v2"]
    assert in_flight_results[0].metadata == {"status": "deleted-mid-search"}

    # Subsequent search starts a fresh snapshot and sees v1 deleted.
    subsequent_results = VectorSearchService(pg_session_factory).search(
        "concurrent_del",
        [0.0, 0.0],
        k=2,
        metric="euclidean",
        tenant_id=pg_tenant.id,
        batch_size=2,
    )
    assert [r.vector_id for r in subsequent_results] == ["v2", "v3"]


def test_multi_batch_heap_replacement_with_ties(
    pg_session_factory: sessionmaker[Session],
    pg_tenant: TenantRecord,
):
    vectors = [
        Vector("a_tie", (1.0, 0.0), {"tag": "a"}),
        Vector("b_tie", (0.0, 1.0), {"tag": "b"}),
        Vector("c_tie", (-1.0, 0.0), {"tag": "c"}),
        Vector("d_tie", (0.0, -1.0), {"tag": "d"}),
        Vector("e_tie", (0.6, 0.8), {"tag": "e"}),
        Vector("f_tie", (0.8, 0.6), {"tag": "f"}),
    ]
    index = BruteForceIndex()
    index.add_many(vectors)

    with pg_session_factory() as session:
        repo = VectorRepository(session, tenant_id=pg_tenant.id)
        repo.create_collection("tie_replace", 2)
        repo.add_vectors("tie_replace", vectors)

    service = VectorSearchService(pg_session_factory)
    results = service.search(
        "tie_replace",
        [0.0, 0.0],
        k=2,
        metric="euclidean",
        tenant_id=pg_tenant.id,
        batch_size=2,
    )
    expected = index.search([0.0, 0.0], k=2, metric="euclidean")

    assert [r.vector_id for r in results] == ["a_tie", "b_tie"]
    assert results == expected


@pytest.mark.parametrize("dim", [128, 384, 768])
def test_vectorized_postgres_batch_boundaries_and_full_ranking_parity(
    pg_session_factory: sessionmaker[Session],
    pg_tenant: TenantRecord,
    dim: int,
):
    import numpy as np

    rng = np.random.default_rng(1000 + dim)
    vecs_arr = rng.normal(0.0, 1.0, size=(15, dim)).astype(np.float32)
    # Add duplicate/exact-power-of-2 scaled tied vectors at unsorted IDs
    # to verify cross-batch tie-breaking without non-power-of-2 mantissa drift.
    vecs_arr[2] = vecs_arr[0].copy()
    vecs_arr[11] = vecs_arr[0] * np.float32(2.0)
    vectors = [
        Vector(f"vec_{i:02d}", tuple(vecs_arr[i].tolist()), {"i": i})
        for i in range(15)
    ]
    index = BruteForceIndex()
    index.add_many(vectors)

    col_name = f"vec_parity_{dim}"
    with pg_session_factory() as session:
        repo = VectorRepository(session, tenant_id=pg_tenant.id)
        repo.create_collection(col_name, dim)
        repo.add_vectors(col_name, vectors)

    query = rng.normal(0.0, 1.0, size=dim).astype(np.float32).tolist()
    expected_full = index.search(query, k=15, metric="cosine")
    service = VectorSearchService(pg_session_factory)

    for batch_size in (2, 5, 100):
        for k in (3, 15, 30):
            got = service.search(
                col_name,
                query,
                k=k,
                metric="cosine",
                tenant_id=pg_tenant.id,
                batch_size=batch_size,
            )
            exp = expected_full[: min(k, len(expected_full))]
            assert [r.vector_id for r in got] == [r.vector_id for r in exp]
            for g, e in zip(got, exp):
                assert g.distance == pytest.approx(e.distance, abs=1e-6)
