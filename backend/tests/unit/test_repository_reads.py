import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import OperationalError

from app.core.exceptions import (
    CollectionNotFoundError,
    CollectionValidationError,
    StorageError,
    VectorValidationError,
)
from app.core.vector import Vector
from app.database.models import CollectionRecord, VectorRecord
from app.storage.repository import VectorRepository

_TENANT_ID = uuid.UUID("11111111-1111-1111-1111-111111111111")


class _ScalarResult:
    def __init__(self, values: list[object]) -> None:
        self._values = values

    def all(self) -> list[object]:
        return list(self._values)


class _ExecuteResult:
    def __init__(self, rows: list[object]) -> None:
        self._rows = rows

    def scalars(self) -> _ScalarResult:
        return _ScalarResult(self._rows)

    def scalar_one(self) -> object:
        return self._rows[0]

    def scalar_one_or_none(self) -> object | None:
        return self._rows[0] if self._rows else None

    def all(self) -> list[object]:
        return list(self._rows)


class _FakeSession:
    """Minimal session stub capturing executed statements without DB I/O."""

    def __init__(self, responder) -> None:
        self._responder = responder
        self.statements: list[object] = []
        self.committed = False
        self.closed = False
        self.rolled_back = False

    def execute(self, stmt):
        self.statements.append(stmt)
        return _ExecuteResult(self._responder(stmt, len(self.statements)))

    def commit(self) -> None:
        self.committed = True

    def close(self) -> None:
        self.closed = True

    def rollback(self) -> None:
        self.rolled_back = True


def _compile_pg(stmt) -> str:
    return str(
        stmt.compile(
            dialect=postgresql.dialect(),
            compile_kwargs={"literal_binds": True},
        )
    )


def test_repository_requires_valid_tenant_id():
    session = _FakeSession(lambda _stmt, _n: [])

    with pytest.raises(TypeError):
        VectorRepository(session)  # type: ignore[call-arg]

    for bad_tenant in (None, "11111111-1111-1111-1111-111111111111", 123):
        with pytest.raises(CollectionValidationError):
            VectorRepository(session, tenant_id=bad_tenant)  # type: ignore[arg-type]


def test_list_collections_empty_and_ordered():
    empty_session = _FakeSession(lambda _stmt, _n: [])
    assert (
        VectorRepository(
            empty_session, tenant_id=_TENANT_ID
        ).list_collections()
        == []
    )

    col_a = SimpleNamespace(id=uuid.uuid4(), name="alpha", dimension=3)
    col_b = SimpleNamespace(id=uuid.uuid4(), name="beta", dimension=4)
    session = _FakeSession(lambda _stmt, _n: [col_a, col_b])
    repo = VectorRepository(session, tenant_id=_TENANT_ID)

    result = repo.list_collections()

    assert result == [col_a, col_b]
    sql = _compile_pg(session.statements[0])
    assert "collections.tenant_id" in sql
    assert "ORDER BY collections.name ASC" in sql
    assert not session.committed


def test_count_vectors_uses_sql_count_and_collection_scope():
    col = SimpleNamespace(id=uuid.uuid4(), name="docs", dimension=2)

    def responder(_stmt, call_num: int):
        if call_num == 1:
            return [col]
        return [0]

    session = _FakeSession(responder)
    repo = VectorRepository(session, tenant_id=_TENANT_ID)

    assert repo.count_vectors("docs") == 0
    assert "collections.tenant_id" in _compile_pg(session.statements[0])
    sql = _compile_pg(session.statements[1])
    assert "count(*)" in sql.lower()
    assert "vectors.collection_id" in sql

    missing_session = _FakeSession(lambda _stmt, _n: [])
    with pytest.raises(CollectionNotFoundError):
        VectorRepository(
            missing_session, tenant_id=_TENANT_ID
        ).count_vectors("missing")


@pytest.mark.parametrize("bad_batch", [0, -1, -100, True, False, 1.5, "5", None])
def test_iter_vector_values_rejects_invalid_batch_size_eagerly(bad_batch):
    session = _FakeSession(lambda _stmt, _n: [])
    repo = VectorRepository(session, tenant_id=_TENANT_ID)

    with pytest.raises(VectorValidationError, match="batch_size"):
        repo.iter_vector_values("docs", batch_size=bad_batch)  # type: ignore[arg-type]

    assert session.statements == []


def test_iter_vector_values_empty_and_keyset_batches():
    col = SimpleNamespace(id=uuid.uuid4(), name="docs", dimension=2)

    def responder(stmt, call_num: int):
        if call_num == 1:
            return [col]
        sql = _compile_pg(stmt)
        if "vectors.vector_id >" not in sql:
            return [("v1", [1, 2]), ("v2", [3, 4])]
        return [("v3", [5, 6])]

    session = _FakeSession(responder)
    repo = VectorRepository(session, tenant_id=_TENANT_ID)

    items = list(repo.iter_vector_values("docs", batch_size=2))

    assert items == [
        ("v1", (1.0, 2.0)),
        ("v2", (3.0, 4.0)),
        ("v3", (5.0, 6.0)),
    ]
    assert len(session.statements) == 3

    first_batch_stmt = session.statements[1]
    col_keys = [col_expr.key for col_expr in first_batch_stmt.selected_columns]
    assert col_keys == ["vector_id", "values"]
    assert "LIMIT 2" in _compile_pg(first_batch_stmt)
    assert "vectors.vector_id > 'v2'" in _compile_pg(session.statements[2])
    assert not session.committed
    assert not session.closed


def test_get_vectors_by_ids_empty_skips_vector_query():
    col = SimpleNamespace(id=uuid.uuid4(), name="docs", dimension=2)
    session = _FakeSession(lambda _stmt, _n: [col])
    repo = VectorRepository(session, tenant_id=_TENANT_ID)

    assert repo.get_vectors_by_ids("docs", []) == []
    assert len(session.statements) == 1


@pytest.mark.parametrize("bad_ids", ["v1", b"v1", {"v1": 1}, 123, None])
def test_get_vectors_by_ids_rejects_invalid_container(bad_ids):
    session = _FakeSession(lambda _stmt, _n: [])
    repo = VectorRepository(session, tenant_id=_TENANT_ID)

    with pytest.raises(VectorValidationError):
        repo.get_vectors_by_ids("docs", bad_ids)  # type: ignore[arg-type]


@pytest.mark.parametrize("bad_id", ["", "   ", 123, None])
def test_get_vectors_by_ids_rejects_invalid_id_element(bad_id):
    session = _FakeSession(lambda _stmt, _n: [])
    repo = VectorRepository(session, tenant_id=_TENANT_ID)

    with pytest.raises(VectorValidationError):
        repo.get_vectors_by_ids("docs", ["v1", bad_id])  # type: ignore[list-item]


def test_get_vectors_by_ids_preserves_requested_order_and_deduplicates():
    col = CollectionRecord(
        id=uuid.uuid4(),
        tenant_id=_TENANT_ID,
        name="docs",
        dimension=2,
    )
    rec_1 = VectorRecord(
        collection_id=col.id,
        vector_id="v1",
        values=[1.0, 0.0],
        metadata_json={"n": 1},
    )
    rec_2 = VectorRecord(
        collection_id=col.id,
        vector_id="v2",
        values=[0.0, 1.0],
        metadata_json={"n": 2},
    )

    def responder(_stmt, call_num: int):
        if call_num == 1:
            return [col]
        # Return in DB order [v1, v2] despite request [v2, missing, v1, v2]
        return [rec_1, rec_2]

    session = _FakeSession(responder)
    repo = VectorRepository(session, tenant_id=_TENANT_ID)

    results = repo.get_vectors_by_ids("docs", ["v2", "missing", "v1", "v2"])

    assert [v.id for v in results] == ["v2", "v1"]
    assert all(isinstance(v, Vector) for v in results)
    assert results[0].metadata == {"n": 2}
    assert results[1].metadata == {"n": 1}

    sql = _compile_pg(session.statements[1])
    assert "vectors.collection_id" in sql
    assert "vectors.vector_id IN" in sql


class _FailingSession(_FakeSession):
    def __init__(self, fail_on_call: int, responder=None) -> None:
        super().__init__(responder or (lambda _stmt, _n: []))
        self._fail_on_call = fail_on_call

    def execute(self, stmt):
        if len(self.statements) + 1 == self._fail_on_call:
            raise OperationalError("SELECT 1", {}, Exception("db lost"))
        return super().execute(stmt)


@pytest.mark.parametrize("autocommit", [True, False])
def test_repository_read_methods_translate_sqlalchemy_errors(autocommit):
    col = SimpleNamespace(id=uuid.uuid4(), name="docs", dimension=2)

    # 1. Fail on collection lookup / list_collections
    s_list = _FailingSession(fail_on_call=1)
    with pytest.raises(StorageError) as exc_info:
        VectorRepository(
            s_list, tenant_id=_TENANT_ID, autocommit=autocommit
        ).list_collections()
    assert isinstance(exc_info.value.__cause__, OperationalError)
    assert not s_list.rolled_back
    assert not s_list.committed

    s_get_col = _FailingSession(fail_on_call=1)
    with pytest.raises(StorageError) as exc_info:
        VectorRepository(
            s_get_col, tenant_id=_TENANT_ID, autocommit=autocommit
        ).get_collection("docs")
    assert isinstance(exc_info.value.__cause__, OperationalError)
    assert not s_get_col.rolled_back

    # 2. Fail on vector read queries after collection lookup succeeds
    for method_call in (
        lambda repo: repo.count_vectors("docs"),
        lambda repo: repo.get_vector("docs", "v1"),
        lambda repo: repo.list_vectors("docs"),
        lambda repo: list(repo.iter_vector_values("docs", batch_size=2)),
        lambda repo: repo.get_vectors_by_ids("docs", ["v1"]),
    ):
        sess = _FailingSession(fail_on_call=2, responder=lambda _s, _n: [col])
        with pytest.raises(StorageError) as exc_info:
            method_call(
                VectorRepository(
                    sess, tenant_id=_TENANT_ID, autocommit=autocommit
                )
            )
        assert isinstance(exc_info.value.__cause__, OperationalError)
        assert not sess.rolled_back
        assert not sess.committed
