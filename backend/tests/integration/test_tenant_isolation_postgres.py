import uuid

import pytest
from sqlalchemy import Engine, event, text
from sqlalchemy.orm import Session, sessionmaker

from app.core.exceptions import (
    CollectionNotFoundError,
    CollectionValidationError,
    VectorNotFoundError,
)
from app.core.vector import Vector
from app.services import CollectionService, VectorSearchService, VectorService
from app.storage.repository import VectorRepository
from scripts.bootstrap_tenant import bootstrap_tenant


def test_repository_and_services_reject_missing_or_invalid_tenant_scope(
    pg_session_factory: sessionmaker[Session],
):
    with pg_session_factory() as session:
        with pytest.raises(TypeError):
            VectorRepository(session)  # type: ignore[call-arg]
        with pytest.raises(TypeError):
            CollectionService(session)  # type: ignore[call-arg]
        with pytest.raises(TypeError):
            VectorService(session)  # type: ignore[call-arg]

        for bad_tenant in (None, "not-a-uuid", str(uuid.uuid4()), 123):
            with pytest.raises(CollectionValidationError):
                VectorRepository(session, tenant_id=bad_tenant)  # type: ignore[arg-type]
            with pytest.raises(CollectionValidationError):
                CollectionService(session, tenant_id=bad_tenant)  # type: ignore[arg-type]
            with pytest.raises(CollectionValidationError):
                VectorService(session, tenant_id=bad_tenant)  # type: ignore[arg-type]

    search_service = VectorSearchService(pg_session_factory)
    with pytest.raises(TypeError):
        search_service.search("any", [1.0, 2.0])  # type: ignore[call-arg]
    for bad_tenant in (None, "bad", str(uuid.uuid4()), 99):
        with pytest.raises(CollectionValidationError):
            search_service.search("any", [1.0, 2.0], tenant_id=bad_tenant)  # type: ignore[arg-type]


def test_postgres_multi_tenant_repository_and_search_isolation(
    pg_session_factory: sessionmaker[Session],
):
    tenant_a, _ = bootstrap_tenant(
        "iso-tenant-a", "key-a", session_factory=pg_session_factory
    )
    tenant_b, _ = bootstrap_tenant(
        "iso-tenant-b", "key-b", session_factory=pg_session_factory
    )

    with pg_session_factory() as session:
        repo_a = VectorRepository(session, tenant_id=tenant_a.id)
        repo_b = VectorRepository(session, tenant_id=tenant_b.id)

        # Identical collection names are allowed with independent dimensions/vectors.
        col_a = repo_a.create_collection("shared", 2)
        col_b = repo_b.create_collection("shared", 3)
        repo_a.create_collection("only_a", 2)
        repo_b.create_collection("only_b", 2)

        assert col_a.id != col_b.id
        assert [c.name for c in repo_a.list_collections()] == ["only_a", "shared"]
        assert [c.name for c in repo_b.list_collections()] == ["only_b", "shared"]

        repo_a.add_vector(
            "shared", Vector("v1", (1.0, 0.0), {"tenant": "a"})
        )
        repo_a.add_vector(
            "only_a", Vector("secret_a", (0.0, 1.0), {"tenant": "a"})
        )
        repo_b.add_vectors(
            "shared",
            [
                Vector("v1", (0.0, 1.0, 0.0), {"tenant": "b1"}),
                Vector("v2", (0.0, 0.0, 1.0), {"tenant": "b2"}),
            ],
        )

    with pg_session_factory() as session:
        repo_a = VectorRepository(session, tenant_id=tenant_a.id)
        repo_b = VectorRepository(session, tenant_id=tenant_b.id)

        assert repo_a.get_collection("only_b") is None
        assert repo_b.get_collection("only_a") is None
        assert repo_a.count_vectors("shared") == 1
        assert repo_b.count_vectors("shared") == 2

        assert list(repo_a.iter_vector_values("shared")) == [("v1", (1.0, 0.0))]
        assert list(repo_b.iter_vector_values("shared")) == [
            ("v1", (0.0, 1.0, 0.0)),
            ("v2", (0.0, 0.0, 1.0)),
        ]
        assert repo_a.get_vectors_by_ids("shared", ["v1", "v2"]) == [
            Vector("v1", (1.0, 0.0), {"tenant": "a"})
        ]

        # Tenant B cannot read, mutate, count, iterate, or delete Tenant A's collection.
        with pytest.raises(CollectionNotFoundError):
            repo_b.delete_collection("only_a")
        with pytest.raises(CollectionNotFoundError):
            repo_b.add_vector("only_a", Vector("x", (1.0, 0.0)))
        with pytest.raises(CollectionNotFoundError):
            repo_b.get_vector("only_a", "secret_a")
        with pytest.raises(CollectionNotFoundError):
            repo_b.delete_vector("only_a", "secret_a")
        with pytest.raises(CollectionNotFoundError):
            repo_b.count_vectors("only_a")
        with pytest.raises(CollectionNotFoundError):
            list(repo_b.iter_vector_values("only_a"))
        with pytest.raises(CollectionNotFoundError):
            repo_b.get_vectors_by_ids("only_a", ["secret_a"])

        # Same vector_id 'v2' belongs only to Tenant B's 'shared' collection.
        with pytest.raises(VectorNotFoundError):
            repo_a.delete_vector("shared", "v2")

    search_svc = VectorSearchService(pg_session_factory)
    res_a = search_svc.search(
        "shared", [1.0, 0.0], k=5, metric="euclidean", tenant_id=tenant_a.id
    )
    res_b = search_svc.search(
        "shared", [0.0, 1.0, 0.0], k=5, metric="euclidean", tenant_id=tenant_b.id
    )
    assert [r.vector_id for r in res_a] == ["v1"]
    assert res_a[0].metadata == {"tenant": "a"}
    assert [r.vector_id for r in res_b] == ["v1", "v2"]
    assert res_b[0].metadata == {"tenant": "b1"}

    with pytest.raises(CollectionNotFoundError):
        search_svc.search("only_a", [0.0, 1.0], tenant_id=tenant_b.id)


def test_collection_and_vector_services_enforce_tenant_boundaries(
    pg_engine: Engine,
    pg_session_factory: sessionmaker[Session],
):
    tenant_a, _ = bootstrap_tenant(
        "svc-tenant-a", "k-a", session_factory=pg_session_factory
    )
    tenant_b, _ = bootstrap_tenant(
        "svc-tenant-b", "k-b", session_factory=pg_session_factory
    )

    with pg_session_factory() as session:
        CollectionService(session, tenant_id=tenant_a.id).create_collection(
            "alpha_only", 2
        )
        CollectionService(session, tenant_id=tenant_a.id).create_collection(
            "shared", 2
        )
        VectorService(session, tenant_id=tenant_a.id).add_vector(
            "alpha_only", Vector("va", (1.0, 0.0), {"src": "a"})
        )
        VectorService(session, tenant_id=tenant_a.id).add_vector(
            "shared", Vector("v_common", (1.0, 0.0), {"src": "a"})
        )

        CollectionService(session, tenant_id=tenant_b.id).create_collection(
            "shared", 2
        )
        VectorService(session, tenant_id=tenant_b.id).add_vector(
            "shared", Vector("v_common", (0.0, 1.0), {"src": "b"})
        )

    executed_collection_queries: list[str] = []

    def _capture_sql(
        _conn, _cursor, statement, _parameters, _context, _executemany
    ):
        if "FROM collections" in statement:
            executed_collection_queries.append(statement)

    event.listen(pg_engine, "before_cursor_execute", _capture_sql)
    try:
        with pg_session_factory() as session:
            col_svc_b = CollectionService(session, tenant_id=tenant_b.id)
            vec_svc_b = VectorService(session, tenant_id=tenant_b.id)

            assert [c.name for c in col_svc_b.list_collections()] == ["shared"]
            with pytest.raises(CollectionNotFoundError):
                col_svc_b.get_collection("alpha_only")
            with pytest.raises(CollectionNotFoundError):
                col_svc_b.delete_collection("alpha_only")

            with pytest.raises(CollectionNotFoundError):
                vec_svc_b.get_vector("alpha_only", "va")
            with pytest.raises(CollectionNotFoundError):
                vec_svc_b.add_vector("alpha_only", Vector("x", (1.0, 0.0)))
            with pytest.raises(CollectionNotFoundError):
                vec_svc_b.add_vectors("alpha_only", [Vector("x", (1.0, 0.0))])
            with pytest.raises(CollectionNotFoundError):
                vec_svc_b.delete_vector("alpha_only", "va")

            assert vec_svc_b.get_vector("shared", "v_common").metadata == {
                "src": "b"
            }
    finally:
        event.remove(pg_engine, "before_cursor_execute", _capture_sql)

    assert executed_collection_queries
    assert all(
        "collections.tenant_id" in sql for sql in executed_collection_queries
    )

    # Confirm Tenant A's data was untouched and VectorSearchService uses REPEATABLE READ.
    observed_isolation: list[str] = []

    class _IsoSpyRepo(VectorRepository):
        def get_collection(self, name: str):
            observed_isolation.append(
                self._session.execute(
                    text("SHOW transaction_isolation")
                ).scalar_one()
            )
            return super().get_collection(name)

    spy_search = VectorSearchService(
        pg_session_factory,
        repository_factory=lambda s, tid: _IsoSpyRepo(
            s, tenant_id=tid, autocommit=False
        ),
    )
    results = spy_search.search(
        "shared", [1.0, 0.0], k=5, metric="cosine", tenant_id=tenant_a.id
    )
    assert observed_isolation == ["repeatable read"]
    assert [r.vector_id for r in results] == ["v_common"]
    assert results[0].metadata == {"src": "a"}
