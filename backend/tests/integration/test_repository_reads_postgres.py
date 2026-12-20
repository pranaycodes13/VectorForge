from types import MappingProxyType

import pytest
from sqlalchemy import Engine, event
from sqlalchemy.orm import Session, sessionmaker

from app.core.exceptions import (
    CollectionNotFoundError,
    VectorValidationError,
)
from app.core.vector import Vector
from app.database.models import TenantRecord
from app.storage.repository import VectorRepository


def test_list_collections_empty_and_deterministic_order(
    pg_session_factory: sessionmaker[Session],
    pg_tenant: TenantRecord,
):
    with pg_session_factory() as session:
        repo = VectorRepository(session, tenant_id=pg_tenant.id)
        assert repo.list_collections() == []

        repo.create_collection("zeta", 3)
        repo.create_collection("alpha", 2)
        repo.create_collection("mu", 4)

    with pg_session_factory() as session:
        repo = VectorRepository(session, tenant_id=pg_tenant.id)
        collections = repo.list_collections()
        assert [c.name for c in collections] == ["alpha", "mu", "zeta"]
        assert [c.dimension for c in collections] == [2, 4, 3]


def test_count_vectors_scoped_to_collection(
    pg_session_factory: sessionmaker[Session],
    pg_tenant: TenantRecord,
):
    with pg_session_factory() as session:
        repo = VectorRepository(session, tenant_id=pg_tenant.id)
        repo.create_collection("empty_col", 2)
        repo.create_collection("col_a", 2)
        repo.create_collection("col_b", 2)

        repo.add_vectors(
            "col_a",
            [Vector("v1", (1.0, 0.0)), Vector("v2", (0.0, 1.0))],
        )
        repo.add_vector("col_b", Vector("v1", (9.0, 9.0)))

    with pg_session_factory() as session:
        repo = VectorRepository(session, tenant_id=pg_tenant.id)
        assert repo.count_vectors("empty_col") == 0
        assert repo.count_vectors("col_a") == 2
        assert repo.count_vectors("col_b") == 1

        with pytest.raises(CollectionNotFoundError):
            repo.count_vectors("nonexistent")


def test_iter_vector_values_empty_collection(
    pg_session_factory: sessionmaker[Session],
    pg_tenant: TenantRecord,
):
    with pg_session_factory() as session:
        repo = VectorRepository(session, tenant_id=pg_tenant.id)
        repo.create_collection("empty_stream", 3)

    with pg_session_factory() as session:
        repo = VectorRepository(session, tenant_id=pg_tenant.id)
        assert list(repo.iter_vector_values("empty_stream", batch_size=2)) == []


def test_iter_vector_values_batches_ordering_precision_and_column_projection(
    pg_engine: Engine,
    pg_session_factory: sessionmaker[Session],
    pg_tenant: TenantRecord,
):
    vectors = [
        Vector("v05", (0.5, 1e-12), {"secret": "m5"}),
        Vector("v01", (0.125, -2.5), {"secret": "m1"}),
        Vector("v07", (3.141592653589793, 1e12), {"secret": "m7"}),
        Vector("v03", (0.3, 0.33), {"secret": "m3"}),
        Vector("v02", (0.2, 0.22), {"secret": "m2"}),
        Vector("v06", (0.6, 0.66), {"secret": "m6"}),
        Vector("v04", (0.4, 0.44), {"secret": "m4"}),
    ]

    with pg_session_factory() as session:
        repo = VectorRepository(session, tenant_id=pg_tenant.id)
        repo.create_collection("streamed", 2)
        repo.add_vectors("streamed", vectors)

    executed_sql: list[str] = []

    def _capture_sql(
        _conn, _cursor, statement, _parameters, _context, _executemany
    ):
        executed_sql.append(statement)

    event.listen(pg_engine, "before_cursor_execute", _capture_sql)
    try:
        with pg_session_factory() as session:
            repo = VectorRepository(session, tenant_id=pg_tenant.id)
            streamed = list(repo.iter_vector_values("streamed", batch_size=3))
    finally:
        event.remove(pg_engine, "before_cursor_execute", _capture_sql)

    import numpy as np

    def _f32(a: float, b: float) -> tuple[float, float]:
        return (float(np.float32(a)), float(np.float32(b)))

    assert streamed == [
        ("v01", _f32(0.125, -2.5)),
        ("v02", _f32(0.2, 0.22)),
        ("v03", _f32(0.3, 0.33)),
        ("v04", _f32(0.4, 0.44)),
        ("v05", _f32(0.5, 1e-12)),
        ("v06", _f32(0.6, 0.66)),
        ("v07", _f32(3.141592653589793, 1e12)),
    ]

    # 1 query for collection lookup + 3 keyset batch queries (3, 3, 1).
    vector_queries = [sql for sql in executed_sql if "FROM vectors" in sql]
    assert len(vector_queries) == 3
    for query in vector_queries:
        assert "vectors.vector_id" in query
        assert "vectors.values" in query
        assert "metadata" not in query


def test_collection_isolation_for_matching_vector_ids(
    pg_session_factory: sessionmaker[Session],
    pg_tenant: TenantRecord,
):
    with pg_session_factory() as session:
        repo = VectorRepository(session, tenant_id=pg_tenant.id)
        repo.create_collection("col_1", 2)
        repo.create_collection("col_2", 2)
        repo.add_vectors(
            "col_1",
            [
                Vector("shared_1", (1.0, 1.0), {"col": 1}),
                Vector("shared_2", (2.0, 2.0), {"col": 1}),
            ],
        )
        repo.add_vectors(
            "col_2",
            [
                Vector("shared_1", (10.0, 10.0), {"col": 2}),
                Vector("only_2", (20.0, 20.0), {"col": 2}),
            ],
        )

    with pg_session_factory() as session:
        repo = VectorRepository(session, tenant_id=pg_tenant.id)
        assert list(repo.iter_vector_values("col_1", batch_size=1)) == [
            ("shared_1", (1.0, 1.0)),
            ("shared_2", (2.0, 2.0)),
        ]
        assert list(repo.iter_vector_values("col_2", batch_size=1)) == [
            ("only_2", (20.0, 20.0)),
            ("shared_1", (10.0, 10.0)),
        ]

        hydrated = repo.get_vectors_by_ids(
            "col_1", ["shared_2", "only_2", "shared_1"]
        )
        assert [v.id for v in hydrated] == ["shared_2", "shared_1"]
        assert [v.metadata["col"] for v in hydrated] == [1, 1]


def test_get_vectors_by_ids_hydration_order_missing_and_empty(
    pg_engine: Engine,
    pg_session_factory: sessionmaker[Session],
    pg_tenant: TenantRecord,
):
    with pg_session_factory() as session:
        repo = VectorRepository(session, tenant_id=pg_tenant.id)
        repo.create_collection("hydrate", 3)
        repo.add_vectors(
            "hydrate",
            [
                Vector("a", (1.0, 0.0, 0.0), {"title": "A", "nested": {"k": 1}}),
                Vector("b", (0.0, 1.0, 0.0), {"title": "B"}),
                Vector("c", (0.0, 0.0, 1.0), {"title": "C"}),
            ],
        )

    executed_sql: list[str] = []

    def _capture_sql(
        _conn, _cursor, statement, _parameters, _context, _executemany
    ):
        executed_sql.append(statement)

    event.listen(pg_engine, "before_cursor_execute", _capture_sql)
    try:
        with pg_session_factory() as session:
            repo = VectorRepository(session, tenant_id=pg_tenant.id)
            empty = repo.get_vectors_by_ids("hydrate", [])
            assert empty == []
            assert not any("FROM vectors" in sql for sql in executed_sql)

            loaded = repo.get_vectors_by_ids(
                "hydrate", ["c", "missing", "a", "c"]
            )
    finally:
        event.remove(pg_engine, "before_cursor_execute", _capture_sql)

    assert [v.id for v in loaded] == ["c", "a"]
    assert loaded[0].values == (0.0, 0.0, 1.0)
    assert loaded[0].metadata == {"title": "C"}
    assert loaded[1].values == (1.0, 0.0, 0.0)
    assert loaded[1].metadata == {"title": "A", "nested": {"k": 1}}
    assert isinstance(loaded[1].metadata, MappingProxyType)


def test_count_and_iteration_reflect_writes_and_deletes(
    pg_session_factory: sessionmaker[Session],
    pg_tenant: TenantRecord,
):
    with pg_session_factory() as session:
        repo = VectorRepository(session, tenant_id=pg_tenant.id)
        repo.create_collection("mutable", 2)
        repo.add_vectors(
            "mutable",
            [
                Vector("v1", (1.0, 1.0)),
                Vector("v2", (2.0, 2.0)),
                Vector("v3", (3.0, 3.0)),
            ],
        )

    with pg_session_factory() as session:
        repo = VectorRepository(session, tenant_id=pg_tenant.id)
        assert repo.count_vectors("mutable") == 3
        repo.delete_vector("mutable", "v2")
        repo.add_vector("mutable", Vector("v4", (4.0, 4.0)))

    with pg_session_factory() as session:
        repo = VectorRepository(session, tenant_id=pg_tenant.id)
        assert repo.count_vectors("mutable") == 3
        assert list(repo.iter_vector_values("mutable", batch_size=2)) == [
            ("v1", (1.0, 1.0)),
            ("v3", (3.0, 3.0)),
            ("v4", (4.0, 4.0)),
        ]

        with pytest.raises(VectorValidationError):
            repo.iter_vector_values("mutable", batch_size=0)
