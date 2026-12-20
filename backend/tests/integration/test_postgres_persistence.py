import uuid
from types import MappingProxyType

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.core.exceptions import (
    CollectionNotFoundError,
    CollectionValidationError,
    DimensionMismatchError,
    DuplicateCollectionError,
    DuplicateVectorError,
    StorageError,
    VectorNotFoundError,
    VectorValidationError,
)
from app.core.vector import Vector
from app.database.models import TenantRecord
from app.database.session import (
    check_database_health,
    create_db_engine,
    get_database_url,
    session_scope,
)
from app.storage.repository import VectorRepository


def test_database_connection_health_check(pg_engine: Engine):
    assert check_database_health(pg_engine) is True


def test_database_health_check_returns_false_on_unreachable_db():
    bad_engine = create_db_engine(
        "postgresql+psycopg://invalid:invalid@127.0.0.1:59999/nonexistent",
        pool_size=1,
        max_overflow=0,
        pool_timeout=1,
    )
    try:
        assert check_database_health(bad_engine) is False
    finally:
        bad_engine.dispose()


def test_get_database_url_rejects_missing_or_wrong_driver(monkeypatch):
    monkeypatch.delenv("MISSING_TEST_URL", raising=False)
    with pytest.raises(StorageError, match="not configured"):
        get_database_url("MISSING_TEST_URL")

    monkeypatch.setenv("BAD_DRIVER_URL", "sqlite:///test.db")
    with pytest.raises(StorageError, match="postgresql\\+psycopg://"):
        get_database_url("BAD_DRIVER_URL")


def test_create_and_retrieve_collection_across_sessions(
    pg_session_factory: sessionmaker[Session],
    pg_tenant: TenantRecord,
):
    with pg_session_factory() as session:
        repo = VectorRepository(session, tenant_id=pg_tenant.id)
        created = repo.create_collection("documents", 384)
        assert created.name == "documents"
        assert created.dimension == 384
        assert created.created_at.tzinfo is not None

    with pg_session_factory() as session:
        repo = VectorRepository(session, tenant_id=pg_tenant.id)
        fetched = repo.get_collection("documents")
        assert fetched is not None
        assert fetched.id == created.id
        assert fetched.name == "documents"
        assert fetched.dimension == 384
        assert repo.get_collection("does-not-exist") is None


def test_duplicate_collection_name_rejected(
    pg_session_factory: sessionmaker[Session],
    pg_tenant: TenantRecord,
):
    with pg_session_factory() as session:
        repo = VectorRepository(session, tenant_id=pg_tenant.id)
        repo.create_collection("embeddings", 128)

        with pytest.raises(DuplicateCollectionError):
            repo.create_collection("embeddings", 128)

        with pytest.raises(DuplicateCollectionError):
            repo.create_collection("embeddings", 256)

    with pg_session_factory() as session:
        repo = VectorRepository(session, tenant_id=pg_tenant.id)
        collection = repo.get_collection("embeddings")
        assert collection is not None
        assert collection.dimension == 128


def test_vector_insert_retrieve_and_immutability_across_sessions(
    pg_session_factory: sessionmaker[Session],
    pg_tenant: TenantRecord,
):
    original = Vector(
        id="doc-1",
        values=(0.125, -2.5, 3.141592653589793),
        metadata={"source": "wiki", "tags": ["ai", "db"], "score": 42},
    )

    with pg_session_factory() as session:
        repo = VectorRepository(session, tenant_id=pg_tenant.id)
        repo.create_collection("docs", 3)
        repo.add_vector("docs", original)

    with pg_session_factory() as session:
        import numpy as np

        repo = VectorRepository(session, tenant_id=pg_tenant.id)
        loaded = repo.get_vector("docs", "doc-1")
        assert loaded is not None
        assert isinstance(loaded, Vector)
        assert loaded.id == "doc-1"
        assert loaded.values == (
            0.125,
            -2.5,
            float(np.float32(3.141592653589793)),
        )
        assert loaded.metadata == {
            "source": "wiki",
            "tags": ["ai", "db"],
            "score": 42,
        }
        assert isinstance(loaded.metadata, MappingProxyType)
        with pytest.raises(TypeError):
            loaded.metadata["source"] = "mutated"  # type: ignore[index]

        assert repo.get_vector("docs", "missing") is None


def test_duplicate_vector_id_rejected_without_overwrite(
    pg_session_factory: sessionmaker[Session],
    pg_tenant: TenantRecord,
):
    first = Vector("v1", (1.0, 2.0), {"ver": 1})
    second = Vector("v1", (9.0, 9.0), {"ver": 2})
    other_collection_vec = Vector("v1", (5.0, 6.0), {"ver": 3})

    with pg_session_factory() as session:
        repo = VectorRepository(session, tenant_id=pg_tenant.id)
        repo.create_collection("col_a", 2)
        repo.create_collection("col_b", 2)
        repo.add_vector("col_a", first)

        with pytest.raises(DuplicateVectorError):
            repo.add_vector("col_a", second)

        # Same vector_id in a different collection is permitted.
        repo.add_vector("col_b", other_collection_vec)

    with pg_session_factory() as session:
        repo = VectorRepository(session, tenant_id=pg_tenant.id)
        assert repo.get_vector("col_a", "v1") == first
        assert repo.get_vector("col_b", "v1") == other_collection_vec


def test_dimension_mismatch_rejected(
    pg_session_factory: sessionmaker[Session],
    pg_tenant: TenantRecord,
):
    with pg_session_factory() as session:
        repo = VectorRepository(session, tenant_id=pg_tenant.id)
        repo.create_collection("three_d", 3)

        with pytest.raises(DimensionMismatchError):
            repo.add_vector("three_d", Vector("v1", (1.0, 2.0)))

        assert repo.list_vectors("three_d") == []


def test_bulk_insertion_and_list_vectors(
    pg_session_factory: sessionmaker[Session],
    pg_tenant: TenantRecord,
):
    vectors = [
        Vector("v1", (1.0, 0.0), {"idx": 1}),
        Vector("v2", (0.0, 1.0), {"idx": 2}),
        Vector("v3", (1.0, 1.0), {"idx": 3}),
    ]

    with pg_session_factory() as session:
        repo = VectorRepository(session, tenant_id=pg_tenant.id)
        repo.create_collection("bulk", 2)
        repo.add_vectors("bulk", [])
        repo.add_vectors("bulk", vectors)

    with pg_session_factory() as session:
        repo = VectorRepository(session, tenant_id=pg_tenant.id)
        stored = repo.list_vectors("bulk")
        assert len(stored) == 3
        assert {v.id for v in stored} == {"v1", "v2", "v3"}
        assert all(isinstance(v, Vector) for v in stored)


def test_atomic_bulk_insertion_on_failures(
    pg_session_factory: sessionmaker[Session],
    pg_tenant: TenantRecord,
):
    with pg_session_factory() as session:
        repo = VectorRepository(session, tenant_id=pg_tenant.id)
        repo.create_collection("atomic", 2)
        repo.add_vector("atomic", Vector("existing", (1.0, 1.0)))

        # Fails due to existing vector ID in batch
        with pytest.raises(DuplicateVectorError):
            repo.add_vectors(
                "atomic",
                [Vector("new_1", (2.0, 2.0)), Vector("existing", (3.0, 3.0))],
            )

        # Fails due to duplicate ID within batch itself
        with pytest.raises(DuplicateVectorError):
            repo.add_vectors(
                "atomic",
                [Vector("dup", (2.0, 2.0)), Vector("dup", (3.0, 3.0))],
            )

        # Fails due to dimension mismatch on second element
        with pytest.raises(DimensionMismatchError):
            repo.add_vectors(
                "atomic",
                [Vector("new_2", (2.0, 2.0)), Vector("bad_dim", (1.0, 2.0, 3.0))],
            )

        # Fails due to non-Vector item on second element
        with pytest.raises(VectorValidationError):
            repo.add_vectors(
                "atomic",
                [Vector("new_3", (2.0, 2.0)), "not-a-vector"],  # type: ignore[list-item]
            )

    with pg_session_factory() as session:
        repo = VectorRepository(session, tenant_id=pg_tenant.id)
        remaining = repo.list_vectors("atomic")
        assert [v.id for v in remaining] == ["existing"]


def test_vector_deletion(
    pg_session_factory: sessionmaker[Session],
    pg_tenant: TenantRecord,
):
    with pg_session_factory() as session:
        repo = VectorRepository(session, tenant_id=pg_tenant.id)
        repo.create_collection("deletable", 2)
        repo.add_vector("deletable", Vector("v1", (1.0, 2.0)))
        repo.add_vector("deletable", Vector("v2", (3.0, 4.0)))
        repo.delete_vector("deletable", "v1")

        with pytest.raises(VectorNotFoundError):
            repo.delete_vector("deletable", "v1")

    with pg_session_factory() as session:
        repo = VectorRepository(session, tenant_id=pg_tenant.id)
        assert repo.get_vector("deletable", "v1") is None
        assert [v.id for v in repo.list_vectors("deletable")] == ["v2"]


def test_collection_cascade_deletion(
    pg_engine: Engine,
    pg_session_factory: sessionmaker[Session],
    pg_tenant: TenantRecord,
):
    with pg_session_factory() as session:
        repo = VectorRepository(session, tenant_id=pg_tenant.id)
        repo.create_collection("cascade_col", 2)
        repo.add_vectors(
            "cascade_col",
            [Vector("v1", (1.0, 2.0)), Vector("v2", (3.0, 4.0))],
        )

    with pg_session_factory() as session:
        repo = VectorRepository(session, tenant_id=pg_tenant.id)
        repo.delete_collection("cascade_col")
        assert repo.get_collection("cascade_col") is None

    with pg_engine.connect() as connection:
        col_count = connection.execute(
            text("SELECT COUNT(*) FROM collections")
        ).scalar_one()
        vec_count = connection.execute(
            text("SELECT COUNT(*) FROM vectors")
        ).scalar_one()
        assert col_count == 0
        assert vec_count == 0


def test_transaction_rollback_with_manual_session_and_scope(
    pg_session_factory: sessionmaker[Session],
    pg_tenant: TenantRecord,
):
    with pg_session_factory() as session:
        repo = VectorRepository(session, tenant_id=pg_tenant.id, autocommit=False)
        repo.create_collection("rolled_back", 2)
        repo.add_vector("rolled_back", Vector("v1", (1.0, 2.0)))
        session.rollback()

    with (
        pytest.raises(RuntimeError, match="boom"),
        session_scope(pg_session_factory) as session,
    ):
        repo = VectorRepository(session, tenant_id=pg_tenant.id, autocommit=False)
        repo.create_collection("scope_rolled_back", 2)
        raise RuntimeError("boom")

    with pg_session_factory() as session:
        repo = VectorRepository(session, tenant_id=pg_tenant.id)
        assert repo.get_collection("rolled_back") is None
        assert repo.get_collection("scope_rolled_back") is None


def test_invalid_inputs_raise_domain_exceptions(
    pg_session_factory: sessionmaker[Session],
    pg_tenant: TenantRecord,
):
    with pg_session_factory() as session:
        repo = VectorRepository(session, tenant_id=pg_tenant.id)

        for bad_name in ("", "   ", None, 123):
            with pytest.raises(CollectionValidationError):
                repo.create_collection(bad_name, 3)  # type: ignore[arg-type]

        for bad_dim in (0, -5, True, False, 1.5, "3"):
            with pytest.raises(CollectionValidationError):
                repo.create_collection("valid", bad_dim)  # type: ignore[arg-type]

        with pytest.raises(CollectionNotFoundError):
            repo.delete_collection("missing")

        with pytest.raises(CollectionNotFoundError):
            repo.add_vector("missing", Vector("v1", (1.0, 2.0)))

        with pytest.raises(CollectionNotFoundError):
            repo.get_vector("missing", "v1")

        with pytest.raises(CollectionNotFoundError):
            repo.list_vectors("missing")

        with pytest.raises(CollectionNotFoundError):
            repo.delete_vector("missing", "v1")

        repo.create_collection("col", 2)

        with pytest.raises(VectorValidationError):
            repo.add_vector("col", "not-a-vector")  # type: ignore[arg-type]

        for bad_container in (123, "abc", b"abc", {"v1": 1}):
            with pytest.raises(VectorValidationError):
                repo.add_vectors("col", bad_container)  # type: ignore[arg-type]

        for bad_vid in ("", "   ", 123):
            with pytest.raises(VectorValidationError):
                repo.get_vector("col", bad_vid)  # type: ignore[arg-type]


def test_postgres_database_constraints_enforced(
    pg_engine: Engine,
    pg_tenant: TenantRecord,
):
    with pg_engine.begin() as connection:
        col_id = uuid.uuid4()
        connection.execute(
            text(
                "INSERT INTO collections (id, tenant_id, name, dimension) "
                "VALUES (:id, :tid, :name, :dim)"
            ),
            {
                "id": col_id,
                "tid": pg_tenant.id,
                "name": "constrained",
                "dim": 2,
            },
        )

    # NULL tenant_id violates NOT NULL constraint after Step 14.4 migration
    with pytest.raises(IntegrityError), pg_engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO collections (id, tenant_id, name, dimension) "
                "VALUES (:id, NULL, 'null_tenant', 2)"
            ),
            {"id": uuid.uuid4()},
        )

    # Empty collection name violates CHECK constraint
    with pytest.raises(IntegrityError), pg_engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO collections (id, tenant_id, name, dimension) "
                "VALUES (:id, :tid, '   ', 2)"
            ),
            {"id": uuid.uuid4(), "tid": pg_tenant.id},
        )

    # Non-positive collection dimension violates CHECK constraint
    with pytest.raises(IntegrityError), pg_engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO collections (id, tenant_id, name, dimension) "
                "VALUES (:id, :tid, 'neg_dim', 0)"
            ),
            {"id": uuid.uuid4(), "tid": pg_tenant.id},
        )

    # Foreign key constraint rejects unknown collection_id
    with pytest.raises(IntegrityError), pg_engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO vectors (id, collection_id, vector_id, values) "
                "VALUES (:id, :cid, 'v1', '[1.0, 2.0]'::vector)"
            ),
            {"id": uuid.uuid4(), "cid": uuid.uuid4()},
        )

    # Empty vector_id violates CHECK constraint
    with pytest.raises(IntegrityError), pg_engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO vectors (id, collection_id, vector_id, values) "
                "VALUES (:id, :cid, '   ', '[1.0, 2.0]'::vector)"
            ),
            {"id": uuid.uuid4(), "cid": col_id},
        )

    # Empty values vector rejected by pgvector type / non-empty constraint
    from sqlalchemy.exc import DataError

    with (
        pytest.raises((IntegrityError, DataError)),
        pg_engine.begin() as connection,
    ):
        connection.execute(
            text(
                "INSERT INTO vectors (id, collection_id, vector_id, values) "
                "VALUES (:id, :cid, 'v_empty', ARRAY[]::real[]::vector)"
            ),
            {"id": uuid.uuid4(), "cid": col_id},
        )

    # Collection dimension > 16000 violates CHECK constraint
    with pytest.raises(IntegrityError), pg_engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO collections (id, tenant_id, name, dimension) "
                "VALUES (:id, :tid, 'too_wide', 16001)"
            ),
            {"id": uuid.uuid4(), "tid": pg_tenant.id},
        )

    # Unique (collection_id, vector_id) constraint enforced at DB level
    with pg_engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO vectors (id, collection_id, vector_id, values) "
                "VALUES (:id, :cid, 'dup', '[1.0, 2.0]'::vector)"
            ),
            {"id": uuid.uuid4(), "cid": col_id},
        )

    with pytest.raises(IntegrityError), pg_engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO vectors (id, collection_id, vector_id, values) "
                "VALUES (:id, :cid, 'dup', '[3.0, 4.0]'::vector)"
            ),
            {"id": uuid.uuid4(), "cid": col_id},
        )
