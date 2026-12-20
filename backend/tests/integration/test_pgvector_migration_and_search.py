import uuid
from pathlib import Path

import numpy as np
import pytest
from alembic.config import Config
from sqlalchemy import Engine, create_engine, event, inspect, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, sessionmaker

from alembic import command
from app.core.exceptions import VectorValidationError
from app.core.numeric_contract import (
    COSINE_LOWER_NORM_BOUND,
    max_safe_float32_component,
)
from app.core.vector import Vector
from app.database.models import TenantRecord
from app.database.session import create_db_engine
from app.indexing import BruteForceIndex
from app.services.search_service import VectorSearchService
from app.storage.repository import VectorRepository
from tests.isolation import get_validated_test_database_url

_BACKEND_DIR = Path(__file__).resolve().parents[2]
_PRE_PGVECTOR_REV = "04e499ce2ac0"
_PGVECTOR_REV = "7f3c2a9b41e0"


def _make_alembic_config(db_url: str) -> Config:
    cfg = Config(str(_BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(_BACKEND_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", db_url)
    return cfg


@pytest.fixture
def disposable_pg_db():
    """Create and tear down an isolated temporary PostgreSQL database."""
    base_url = make_url(get_validated_test_database_url("TEST_DATABASE_URL"))
    temp_db_name = f"vectorforge_test_pgv_{uuid.uuid4().hex[:10]}"
    admin_url = base_url.set(database="postgres")
    mig_url = base_url.set(database=temp_db_name)

    admin_engine = create_engine(admin_url, isolation_level="AUTOCOMMIT")
    with admin_engine.connect() as conn:
        conn.execute(text(f'CREATE DATABASE "{temp_db_name}"'))

    mig_engine = create_db_engine(
        mig_url.render_as_string(hide_password=False),
        pool_size=2,
        max_overflow=0,
        statement_timeout_ms=120000,
    )
    try:
        yield mig_url.render_as_string(hide_password=False), mig_engine
    finally:
        mig_engine.dispose()
        with admin_engine.connect() as conn:
            conn.execute(
                text(
                    "SELECT pg_terminate_backend(pid) "
                    "FROM pg_stat_activity "
                    "WHERE datname = :db AND pid <> pg_backend_pid()"
                ),
                {"db": temp_db_name},
            )
            conn.execute(text(f'DROP DATABASE IF EXISTS "{temp_db_name}"'))
        admin_engine.dispose()


def test_pgvector_migration_upgrade_downgrade_and_collation(
    disposable_pg_db: tuple[str, Engine],
):
    mig_url, mig_engine = disposable_pg_db
    cfg = _make_alembic_config(mig_url)
    command.upgrade(cfg, _PRE_PGVECTOR_REV)

    tid = uuid.uuid4()
    cid = uuid.uuid4()
    vid = uuid.uuid4()
    with mig_engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO tenants (id, name, is_active) "
                "VALUES (:id, 'pgv-mig-tenant', true)"
            ),
            {"id": tid},
        )
        conn.execute(
            text(
                "INSERT INTO collections (id, tenant_id, name, dimension) "
                "VALUES (:id, :tid, 'legacy_docs', 3)"
            ),
            {"id": cid, "tid": tid},
        )
        conn.execute(
            text(
                "INSERT INTO vectors (id, collection_id, vector_id, values, metadata) "
                "VALUES (:id, :cid, 'vec-1', ARRAY[0.125, -2.5, 3.141592653589793]::double precision[], "
                "'{\"src\": \"legacy\"}'::jsonb)"
            ),
            {"id": vid, "cid": cid},
        )

    command.upgrade(cfg, _PGVECTOR_REV)

    with mig_engine.connect() as conn:
        rev = conn.execute(
            text("SELECT version_num FROM alembic_version")
        ).scalar_one()
        assert rev == _PGVECTOR_REV

        ext = conn.execute(
            text("SELECT extversion FROM pg_extension WHERE extname = 'vector'")
        ).scalar_one()
        assert ext.startswith("1.")

        col_info = conn.execute(
            text(
                "SELECT a.attname, format_type(a.atttypid, a.atttypmod), c.collname "
                "FROM pg_attribute a "
                "LEFT JOIN pg_collation c ON c.oid = a.attcollation "
                "WHERE a.attrelid = 'public.vectors'::regclass "
                "AND a.attname IN ('vector_id', 'values') "
                "ORDER BY a.attname"
            )
        ).all()
        assert col_info == [
            ("values", "vector", None),
            ("vector_id", "text", "C"),
        ]

        idx_methods = {
            r[0]: r[1]
            for r in conn.execute(
                text(
                    "SELECT i.relname, am.amname "
                    "FROM pg_index ix "
                    "JOIN pg_class i ON i.oid = ix.indexrelid "
                    "JOIN pg_am am ON am.oid = i.relam "
                    "WHERE ix.indrelid = 'public.vectors'::regclass"
                )
            ).all()
        }
        assert "hnsw" not in idx_methods.values()
        assert "ivfflat" not in idx_methods.values()

        migrated_vals = conn.execute(
            text("SELECT values::real[] FROM vectors WHERE id = :id"),
            {"id": vid},
        ).scalar_one()
        assert [float(np.float32(x)) for x in migrated_vals] == [
            0.125,
            -2.5,
            float(np.float32(3.141592653589793)),
        ]

    # Downgrade restores double precision[] and default collation cleanly.
    command.downgrade(cfg, _PRE_PGVECTOR_REV)
    with mig_engine.connect() as conn:
        assert (
            conn.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar_one()
            == _PRE_PGVECTOR_REV
        )
        col_types = dict(
            conn.execute(
                text(
                    "SELECT a.attname, format_type(a.atttypid, a.atttypmod) "
                    "FROM pg_attribute a "
                    "WHERE a.attrelid = 'public.vectors'::regclass "
                    "AND a.attname IN ('vector_id', 'values') "
                    "ORDER BY a.attname"
                )
            ).all()
        )
        assert col_types == {
            "values": "double precision[]",
            "vector_id": "text",
        }
        assert inspect(mig_engine).has_table("vectors")

    # Re-upgrade passes cleanly.
    command.upgrade(cfg, _PGVECTOR_REV)


def test_pgvector_migration_aborts_before_ddl_on_contract_violation(
    disposable_pg_db: tuple[str, Engine],
):
    mig_url, mig_engine = disposable_pg_db
    cfg = _make_alembic_config(mig_url)
    command.upgrade(cfg, _PRE_PGVECTOR_REV)

    tid = uuid.uuid4()
    cid = uuid.uuid4()
    with mig_engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO tenants (id, name, is_active) "
                "VALUES (:id, 'bad-legacy-tenant', true)"
            ),
            {"id": tid},
        )
        conn.execute(
            text(
                "INSERT INTO collections (id, tenant_id, name, dimension) "
                "VALUES (:id, :tid, 'bad_legacy', 2)"
            ),
            {"id": cid, "tid": tid},
        )
        conn.execute(
            text(
                "INSERT INTO vectors (id, collection_id, vector_id, values) "
                "VALUES (:id, :cid, 'underflow-vec', ARRAY[1.0, 1e-200]::double precision[])"
            ),
            {"id": uuid.uuid4(), "cid": cid},
        )

    with pytest.raises(RuntimeError, match="underflow-vec"):
        command.upgrade(cfg, _PGVECTOR_REV)

    with mig_engine.connect() as conn:
        assert (
            conn.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar_one()
            == _PRE_PGVECTOR_REV
        )
        col_type = conn.execute(
            text(
                "SELECT format_type(atttypid, atttypmod) "
                "FROM pg_attribute "
                "WHERE attrelid = 'public.vectors'::regclass AND attname = 'values'"
            )
        ).scalar_one()
        assert col_type == "double precision[]"


def test_repeatable_read_concurrent_zero_vector_snapshot_and_unicode_collate_c(
    pg_engine: Engine,
    pg_session_factory: sessionmaker[Session],
    pg_tenant: TenantRecord,
):
    # Mix Unicode, case, punctuation, and emoji IDs to verify PostgreSQL COLLATE "C"
    # tie-breaking matches Python code-point ordering.
    unicode_ids = ["z", "a", "B", "_prefix", "é_accent", "😀_emoji"]
    with pg_session_factory() as session:
        repo = VectorRepository(session, tenant_id=pg_tenant.id)
        repo.create_collection("snap_cosine", 2)
        repo.add_vectors(
            "snap_cosine",
            [Vector(vid, (1.0, 0.0), {"id": vid}) for vid in unicode_ids],
        )

    class _ConcurrentZeroInsertRepo(VectorRepository):
        def search_vectors(
            self,
            collection_name: str,
            query,
            *,
            k: int = 5,
            metric: str = "cosine",
            collection=None,
        ):
            # Snapshot is already active from get_collection() in REPEATABLE READ.
            with pg_session_factory() as other_session:
                VectorRepository(
                    other_session, tenant_id=pg_tenant.id
                ).add_vector(
                    collection_name,
                    Vector("late_zero", (0.0, 0.0), {"late": True}),
                )
            return super().search_vectors(
                collection_name,
                query,
                k=k,
                metric=metric,
                collection=collection,
            )

    spy_svc = VectorSearchService(
        pg_session_factory,
        repository_factory=lambda s, tid: _ConcurrentZeroInsertRepo(
            s, tenant_id=tid, autocommit=False
        ),
    )
    in_flight = spy_svc.search(
        "snap_cosine",
        [1.0, 0.0],
        k=10,
        metric="cosine",
        tenant_id=pg_tenant.id,
    )
    assert [r.vector_id for r in in_flight] == sorted(unicode_ids)
    assert "late_zero" not in [r.vector_id for r in in_flight]

    # New snapshot sees the committed zero vector -> rejected for cosine, allowed for L2/L1.
    regular_svc = VectorSearchService(pg_session_factory)
    with pytest.raises(VectorValidationError, match="zero vectors"):
        regular_svc.search(
            "snap_cosine",
            [1.0, 0.0],
            k=5,
            metric="cosine",
            tenant_id=pg_tenant.id,
        )

    l2_res = regular_svc.search(
        "snap_cosine",
        [0.0, 0.0],
        k=1,
        metric="euclidean",
        tenant_id=pg_tenant.id,
    )
    assert l2_res[0].vector_id == "late_zero"
    assert l2_res[0].distance == pytest.approx(0.0)


def test_search_does_not_transfer_all_vectors_or_losing_metadata_and_parity(
    pg_engine: Engine,
    pg_session_factory: sessionmaker[Session],
    pg_tenant: TenantRecord,
):
    rng = np.random.default_rng(20261218)
    dim = 16
    raw_vecs = rng.normal(0.0, 1.0, size=(25, dim)).astype(np.float32)
    vectors = [
        Vector(f"row_{i:02d}", tuple(raw_vecs[i].tolist()), {"secret_idx": i})
        for i in range(25)
    ]
    oracle = BruteForceIndex()
    oracle.add_many(vectors)

    with pg_session_factory() as session:
        repo = VectorRepository(session, tenant_id=pg_tenant.id)
        repo.create_collection("bounded_wire", dim)
        repo.add_vectors("bounded_wire", vectors)

    query = rng.normal(0.0, 1.0, size=dim).astype(np.float32).tolist()
    svc = VectorSearchService(pg_session_factory)

    executed_sql: list[str] = []

    def _capture(
        _conn, _cursor, statement, _parameters, _context, _executemany
    ):
        executed_sql.append(statement)

    event.listen(pg_engine, "before_cursor_execute", _capture)
    try:
        for metric in ("cosine", "euclidean", "manhattan"):
            got = svc.search(
                "bounded_wire",
                query,
                k=3,
                metric=metric,
                tenant_id=pg_tenant.id,
            )
            exp = oracle.search(query, k=3, metric=metric)
            assert [r.vector_id for r in got] == [r.vector_id for r in exp]
            for g, e in zip(got, exp):
                assert g.distance == pytest.approx(e.distance, abs=1e-6)
    finally:
        event.remove(pg_engine, "before_cursor_execute", _capture)

    # Every search CTE applies LIMIT inside topk before joining metadata.
    cte_sql = [s for s in executed_sql if "WITH topk AS" in s]
    assert len(cte_sql) == 3
    for sql in cte_sql:
        assert "LIMIT" in sql
        assert "vectors.metadata" in sql


def test_boundary_vectors_persist_and_search_finitely_in_pgvector(
    pg_session_factory: sessionmaker[Session],
    pg_tenant: TenantRecord,
):
    dim = 16
    safe_max = max_safe_float32_component(dim)
    at_lower = np.float32(COSINE_LOWER_NORM_BOUND)
    if float(at_lower) < COSINE_LOWER_NORM_BOUND:
        at_lower = np.nextafter(at_lower, np.float32(np.inf))

    with pg_session_factory() as session:
        repo = VectorRepository(session, tenant_id=pg_tenant.id)
        repo.create_collection("bounds", dim)
        repo.add_vectors(
            "bounds",
            [
                Vector("upper_pos", tuple([safe_max] * dim), {"kind": "upper+"}),
                Vector("upper_neg", tuple([-safe_max] * dim), {"kind": "upper-"}),
                Vector(
                    "lower_norm",
                    tuple([float(at_lower)] + [0.0] * (dim - 1)),
                    {"kind": "lower"},
                ),
            ],
        )

    svc = VectorSearchService(pg_session_factory)
    for metric in ("cosine", "euclidean", "manhattan"):
        res = svc.search(
            "bounds",
            [safe_max] * dim,
            k=3,
            metric=metric,
            tenant_id=pg_tenant.id,
        )
        assert len(res) == 3
        assert all(np.isfinite(r.distance) for r in res)
