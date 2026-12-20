import hashlib
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from alembic.config import Config
from sqlalchemy import Engine, create_engine, inspect, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from alembic import command
from app.database.models import ApiKeyRecord, CollectionRecord, TenantRecord
from app.database.session import create_db_engine
from tests.isolation import get_validated_test_database_url

_BACKEND_DIR = Path(__file__).resolve().parents[2]
_INITIAL_REV = "295b639a96e3"
_NEW_REV = "93118411375d"
_FINAL_REV = "04e499ce2ac0"


def _make_alembic_config(db_url: str) -> Config:
    cfg = Config(str(_BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(_BACKEND_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", db_url)
    return cfg


@pytest.fixture
def disposable_pg_db() -> Iterator[tuple[str, Engine]]:
    """Create and tear down a unique disposable PostgreSQL database."""
    base_url = make_url(get_validated_test_database_url("TEST_DATABASE_URL"))
    db_name = f"vectorforge_mig_test_{uuid.uuid4().hex[:12]}"
    assert db_name not in {"vectorforge", "vectorforge_test"}

    admin_url = base_url.set(database="postgres")
    admin_engine = create_engine(
        admin_url.render_as_string(hide_password=False),
        isolation_level="AUTOCOMMIT",
    )
    with admin_engine.connect() as conn:
        conn.execute(text(f'CREATE DATABASE "{db_name}"'))

    mig_url = base_url.set(database=db_name).render_as_string(
        hide_password=False
    )
    mig_engine = create_db_engine(mig_url, pool_size=1, max_overflow=0)
    try:
        yield mig_url, mig_engine
    finally:
        mig_engine.dispose()
        with admin_engine.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{db_name}" WITH (FORCE)'))
        admin_engine.dispose()


def test_migration_upgrade_preserves_and_backfills_populated_db(
    disposable_pg_db: tuple[str, Engine],
):
    mig_url, mig_engine = disposable_pg_db
    cfg = _make_alembic_config(mig_url)
    command.upgrade(cfg, _INITIAL_REV)

    col_a_id = uuid.uuid4()
    col_b_id = uuid.uuid4()
    vec_1_id = uuid.uuid4()
    vec_2_id = uuid.uuid4()
    vec_3_id = uuid.uuid4()

    with mig_engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO collections (id, name, dimension) VALUES "
                "(:id1, 'alpha', 3), (:id2, 'beta', 2)"
            ),
            {"id1": col_a_id, "id2": col_b_id},
        )
        conn.execute(
            text(
                "INSERT INTO vectors "
                "(id, collection_id, vector_id, values, metadata) VALUES "
                "(:vid1, :cid1, 'doc-1', "
                "ARRAY[0.125, -2.5, 3.141592653589793]::double precision[], "
                "'{\"source\": \"wiki\", \"tags\": [\"ai\", \"db\"]}'::jsonb), "
                "(:vid2, :cid1, 'doc-2', "
                "ARRAY[1.0, 2.0, 3.0]::double precision[], "
                "'{\"page\": 4}'::jsonb), "
                "(:vid3, :cid2, 'vec-b', "
                "ARRAY[-0.5, 0.75]::double precision[], "
                "'{\"active\": true}'::jsonb)"
            ),
            {
                "vid1": vec_1_id,
                "cid1": col_a_id,
                "vid2": vec_2_id,
                "vid3": vec_3_id,
                "cid2": col_b_id,
            },
        )

    command.upgrade(cfg, _NEW_REV)

    with mig_engine.connect() as conn:
        rev = conn.execute(
            text("SELECT version_num FROM alembic_version")
        ).scalar_one()
        assert rev == _NEW_REV

        tenants = conn.execute(
            text("SELECT id, name, is_active FROM tenants")
        ).all()
        assert len(tenants) == 1
        default_tenant_id, tenant_name, is_active = tenants[0]
        assert tenant_name == "default"
        assert is_active is True

        collections = conn.execute(
            text(
                "SELECT id, tenant_id, name, dimension "
                "FROM collections ORDER BY name"
            )
        ).all()
        assert collections == [
            (col_a_id, default_tenant_id, "alpha", 3),
            (col_b_id, default_tenant_id, "beta", 2),
        ]

        vectors = conn.execute(
            text(
                "SELECT id, collection_id, vector_id, values, metadata "
                "FROM vectors ORDER BY vector_id"
            )
        ).all()
        assert vectors == [
            (
                vec_1_id,
                col_a_id,
                "doc-1",
                [0.125, -2.5, 3.141592653589793],
                {"source": "wiki", "tags": ["ai", "db"]},
            ),
            (vec_2_id, col_a_id, "doc-2", [1.0, 2.0, 3.0], {"page": 4}),
            (vec_3_id, col_b_id, "vec-b", [-0.5, 0.75], {"active": True}),
        ]

    # ON DELETE RESTRICT blocks deleting default tenant while collections exist.
    with pytest.raises(IntegrityError), mig_engine.begin() as conn:
        conn.execute(
            text("DELETE FROM tenants WHERE id = :tid"),
            {"tid": default_tenant_id},
        )

    # Global unique collection name constraint remains active in transitional stage.
    with pytest.raises(IntegrityError), mig_engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO collections (id, tenant_id, name, dimension) "
                "VALUES (:id, NULL, 'alpha', 3)"
            ),
            {"id": uuid.uuid4()},
        )


def test_migration_upgrade_on_empty_db_creates_no_default_tenant(
    disposable_pg_db: tuple[str, Engine],
):
    mig_url, mig_engine = disposable_pg_db
    cfg = _make_alembic_config(mig_url)
    command.upgrade(cfg, _INITIAL_REV)
    command.upgrade(cfg, _NEW_REV)

    inspector = inspect(mig_engine)
    tables = set(inspector.get_table_names())
    assert {"tenants", "api_keys", "collections", "vectors"}.issubset(tables)

    cols = {c["name"]: c for c in inspector.get_columns("collections")}
    assert cols["tenant_id"]["nullable"] is True

    with mig_engine.connect() as conn:
        tenant_count = conn.execute(
            text("SELECT COUNT(*) FROM tenants")
        ).scalar_one()
        assert tenant_count == 0

    # Transitional schema allows NULL tenant_id until mandatory migration runs.
    col_id = uuid.uuid4()
    with mig_engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO collections (id, tenant_id, name, dimension) "
                "VALUES (:id, NULL, 'legacy_compat', 2)"
            ),
            {"id": col_id},
        )
        row = conn.execute(
            text("SELECT tenant_id FROM collections WHERE id = :id"),
            {"id": col_id},
        ).one()
        assert row[0] is None


def test_migration_downgrade_preserves_collections_and_vectors(
    disposable_pg_db: tuple[str, Engine],
):
    mig_url, mig_engine = disposable_pg_db
    cfg = _make_alembic_config(mig_url)
    command.upgrade(cfg, _NEW_REV)

    tenant_id = uuid.uuid4()
    col_owned_id = uuid.uuid4()
    col_null_id = uuid.uuid4()
    vec_id = uuid.uuid4()
    key_hash = hashlib.sha256(b"test-secret").hexdigest()

    with mig_engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO tenants (id, name, is_active) "
                "VALUES (:tid, 'workspace-a', true)"
            ),
            {"tid": tenant_id},
        )
        conn.execute(
            text(
                "INSERT INTO api_keys "
                "(id, tenant_id, public_id, key_hash, name) "
                "VALUES (:kid, :tid, :pid, :hash, 'ci-key')"
            ),
            {
                "kid": uuid.uuid4(),
                "tid": tenant_id,
                "pid": "a" * 32,
                "hash": key_hash,
            },
        )
        conn.execute(
            text(
                "INSERT INTO collections (id, tenant_id, name, dimension) "
                "VALUES (:c1, :tid, 'owned_col', 2), "
                "(:c2, NULL, 'legacy_col', 3)"
            ),
            {"c1": col_owned_id, "c2": col_null_id, "tid": tenant_id},
        )
        conn.execute(
            text(
                "INSERT INTO vectors "
                "(id, collection_id, vector_id, values, metadata) "
                "VALUES (:vid, :cid, 'v1', ARRAY[4.0, 5.0]::double precision[], "
                "'{\"keep\": true}'::jsonb)"
            ),
            {"vid": vec_id, "cid": col_owned_id},
        )

    command.downgrade(cfg, _INITIAL_REV)

    inspector = inspect(mig_engine)
    tables = set(inspector.get_table_names())
    assert "tenants" not in tables
    assert "api_keys" not in tables
    col_names = {c["name"] for c in inspector.get_columns("collections")}
    assert "tenant_id" not in col_names

    with mig_engine.connect() as conn:
        rev = conn.execute(
            text("SELECT version_num FROM alembic_version")
        ).scalar_one()
        assert rev == _INITIAL_REV

        cols = conn.execute(
            text("SELECT id, name, dimension FROM collections ORDER BY name")
        ).all()
        assert cols == [
            (col_null_id, "legacy_col", 3),
            (col_owned_id, "owned_col", 2),
        ]

        vecs = conn.execute(
            text(
                "SELECT id, collection_id, vector_id, values, metadata "
                "FROM vectors"
            )
        ).all()
        assert vecs == [
            (vec_id, col_owned_id, "v1", [4.0, 5.0], {"keep": True}),
        ]

    # Global collection-name uniqueness remains intact after downgrade.
    with pytest.raises(IntegrityError), mig_engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO collections (id, name, dimension) "
                "VALUES (:id, 'owned_col', 2)"
            ),
            {"id": uuid.uuid4()},
        )

    # Re-upgrading back to _NEW_REV succeeds cleanly and backfills legacy_col.
    command.upgrade(cfg, _NEW_REV)
    with mig_engine.connect() as conn:
        rev = conn.execute(
            text("SELECT version_num FROM alembic_version")
        ).scalar_one()
        assert rev == _NEW_REV


def test_tenant_and_api_key_constraints_and_fk_behavior(
    pg_engine: Engine,
    pg_session_factory: sessionmaker[Session],
):
    valid_hash = hashlib.sha256(b"random-secret").hexdigest()
    expires = datetime.now(UTC) + timedelta(days=30)

    with pg_session_factory() as session:
        tenant = TenantRecord(name="acme-corp")
        session.add(tenant)
        session.flush()
        assert tenant.is_active is True
        assert tenant.created_at.tzinfo is not None

        key = ApiKeyRecord(
            tenant_id=tenant.id,
            public_id="0123456789abcdef0123456789abcdef",
            key_hash=valid_hash,
            name="primary-ingest",
            expires_at=expires,
        )
        session.add(key)
        collection = CollectionRecord(
            tenant_id=tenant.id,
            name="tenant_docs",
            dimension=4,
        )
        session.add(collection)
        session.commit()

        tenant_id = tenant.id
        collection_id = collection.id

    # Unique tenant name enforced
    with pytest.raises(IntegrityError), pg_engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO tenants (id, name) VALUES (:id, 'acme-corp')"
            ),
            {"id": uuid.uuid4()},
        )

    # Non-empty tenant name enforced
    with pytest.raises(IntegrityError), pg_engine.begin() as conn:
        conn.execute(
            text("INSERT INTO tenants (id, name) VALUES (:id, '   ')"),
            {"id": uuid.uuid4()},
        )

    # Invalid key_hash (not 64 lowercase hex chars) rejected
    for bad_hash in ("short", "g" * 64, "A" * 64):
        with pytest.raises(IntegrityError), pg_engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO api_keys "
                    "(id, tenant_id, public_id, key_hash, name) "
                    "VALUES (:id, :tid, :pid, :hash, 'bad')"
                ),
                {
                    "id": uuid.uuid4(),
                    "tid": tenant_id,
                    "pid": uuid.uuid4().hex,
                    "hash": bad_hash,
                },
            )

    # Unique public_id enforced
    with pytest.raises(IntegrityError), pg_engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO api_keys "
                "(id, tenant_id, public_id, key_hash, name) "
                "VALUES (:id, :tid, :pid, :hash, 'dup-pid')"
            ),
            {
                "id": uuid.uuid4(),
                "tid": tenant_id,
                "pid": "0123456789abcdef0123456789abcdef",
                "hash": valid_hash,
            },
        )

    # ON DELETE RESTRICT prevents deleting tenant while collection references it
    with pytest.raises(IntegrityError), pg_engine.begin() as conn:
        conn.execute(
            text("DELETE FROM tenants WHERE id = :tid"),
            {"tid": tenant_id},
        )

    # Once collection is removed, deleting tenant cascades to api_keys
    with pg_engine.begin() as conn:
        conn.execute(
            text("DELETE FROM collections WHERE id = :cid"),
            {"cid": collection_id},
        )
        conn.execute(
            text("DELETE FROM tenants WHERE id = :tid"),
            {"tid": tenant_id},
        )

    with pg_engine.connect() as conn:
        remaining_keys = conn.execute(
            text("SELECT COUNT(*) FROM api_keys WHERE tenant_id = :tid"),
            {"tid": tenant_id},
        ).scalar_one()
        assert remaining_keys == 0


def test_final_ownership_migration_backfills_preserves_and_scopes_uniqueness(
    disposable_pg_db: tuple[str, Engine],
):
    mig_url, mig_engine = disposable_pg_db
    cfg = _make_alembic_config(mig_url)
    command.upgrade(cfg, _NEW_REV)

    named_tenant_id = uuid.uuid4()
    default_tenant_id = uuid.uuid4()
    col_default_id = uuid.uuid4()
    col_named_id = uuid.uuid4()
    col_null_id = uuid.uuid4()
    vec_1_id = uuid.uuid4()
    vec_2_id = uuid.uuid4()

    with mig_engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO tenants (id, name, is_active) VALUES "
                "(:def_id, 'default', true), (:named_id, 'team-alpha', true)"
            ),
            {"def_id": default_tenant_id, "named_id": named_tenant_id},
        )
        conn.execute(
            text(
                "INSERT INTO collections (id, tenant_id, name, dimension) "
                "VALUES "
                "(:c_def, :def_id, 'default_docs', 2), "
                "(:c_named, :named_id, 'alpha_docs', 3), "
                "(:c_null, NULL, 'transitional_null_docs', 2)"
            ),
            {
                "c_def": col_default_id,
                "def_id": default_tenant_id,
                "c_named": col_named_id,
                "named_id": named_tenant_id,
                "c_null": col_null_id,
            },
        )
        conn.execute(
            text(
                "INSERT INTO vectors "
                "(id, collection_id, vector_id, values, metadata) VALUES "
                "(:v1, :c_named, 'vec-alpha', "
                "ARRAY[0.5, 1.5, -2.5]::double precision[], "
                "'{\"owner\": \"alpha\"}'::jsonb), "
                "(:v2, :c_null, 'vec-legacy', "
                "ARRAY[3.0, 4.0]::double precision[], "
                "'{\"legacy\": true}'::jsonb)"
            ),
            {
                "v1": vec_1_id,
                "c_named": col_named_id,
                "v2": vec_2_id,
                "c_null": col_null_id,
            },
        )

    command.upgrade(cfg, _FINAL_REV)

    inspector = inspect(mig_engine)
    cols = {c["name"]: c for c in inspector.get_columns("collections")}
    assert cols["tenant_id"]["nullable"] is False

    unique_names = {
        c["name"] for c in inspector.get_unique_constraints("collections")
    }
    assert "uq_collections_tenant_id_name" in unique_names
    assert "uq_collections_name" not in unique_names

    index_names = {idx["name"] for idx in inspector.get_indexes("collections")}
    assert "ix_collections_tenant_id" not in index_names

    with mig_engine.connect() as conn:
        rev = conn.execute(
            text("SELECT version_num FROM alembic_version")
        ).scalar_one()
        assert rev == _FINAL_REV

        tenants = conn.execute(
            text("SELECT name FROM tenants ORDER BY name")
        ).scalars().all()
        assert tenants == ["default", "team-alpha"]

        rows = conn.execute(
            text(
                "SELECT id, tenant_id, name, dimension "
                "FROM collections ORDER BY name"
            )
        ).all()
        assert rows == [
            (col_named_id, named_tenant_id, "alpha_docs", 3),
            (col_default_id, default_tenant_id, "default_docs", 2),
            (col_null_id, default_tenant_id, "transitional_null_docs", 2),
        ]

        vecs = conn.execute(
            text(
                "SELECT id, collection_id, vector_id, values, metadata "
                "FROM vectors ORDER BY vector_id"
            )
        ).all()
        assert vecs == [
            (vec_1_id, col_named_id, "vec-alpha", [0.5, 1.5, -2.5], {"owner": "alpha"}),
            (vec_2_id, col_null_id, "vec-legacy", [3.0, 4.0], {"legacy": True}),
        ]

    # Different tenants can now use the same collection name.
    shared_col_id = uuid.uuid4()
    with mig_engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO collections (id, tenant_id, name, dimension) "
                "VALUES (:id, :tid, 'alpha_docs', 4)"
            ),
            {"id": shared_col_id, "tid": default_tenant_id},
        )

    # Duplicate collection name within the same tenant is still rejected.
    with pytest.raises(IntegrityError), mig_engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO collections (id, tenant_id, name, dimension) "
                "VALUES (:id, :tid, 'alpha_docs', 5)"
            ),
            {"id": uuid.uuid4(), "tid": named_tenant_id},
        )

    # Downgrade must fail safely with actionable error while collisions exist.
    with pytest.raises(RuntimeError, match="alpha_docs"):
        command.downgrade(cfg, _NEW_REV)

    with mig_engine.connect() as conn:
        rev = conn.execute(
            text("SELECT version_num FROM alembic_version")
        ).scalar_one()
        assert rev == _FINAL_REV

    # Resolve collision and verify downgrade + re-upgrade succeed cleanly.
    with mig_engine.begin() as conn:
        conn.execute(
            text("DELETE FROM collections WHERE id = :id"),
            {"id": shared_col_id},
        )

    command.downgrade(cfg, _NEW_REV)
    downgraded_inspector = inspect(mig_engine)
    dg_cols = {
        c["name"]: c for c in downgraded_inspector.get_columns("collections")
    }
    assert dg_cols["tenant_id"]["nullable"] is True
    dg_uniques = {
        c["name"]
        for c in downgraded_inspector.get_unique_constraints("collections")
    }
    assert "uq_collections_name" in dg_uniques
    assert "uq_collections_tenant_id_name" not in dg_uniques
    dg_indexes = {
        idx["name"] for idx in downgraded_inspector.get_indexes("collections")
    }
    assert "ix_collections_tenant_id" in dg_indexes

    command.upgrade(cfg, _FINAL_REV)
    with mig_engine.connect() as conn:
        assert (
            conn.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar_one()
            == _FINAL_REV
        )


def test_final_ownership_migration_skips_default_tenant_when_no_nulls(
    disposable_pg_db: tuple[str, Engine],
):
    mig_url, mig_engine = disposable_pg_db
    cfg = _make_alembic_config(mig_url)
    command.upgrade(cfg, _NEW_REV)

    named_tenant_id = uuid.uuid4()
    with mig_engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO tenants (id, name, is_active) "
                "VALUES (:tid, 'only-owned', true)"
            ),
            {"tid": named_tenant_id},
        )
        conn.execute(
            text(
                "INSERT INTO collections (id, tenant_id, name, dimension) "
                "VALUES (:cid, :tid, 'owned', 2)"
            ),
            {"cid": uuid.uuid4(), "tid": named_tenant_id},
        )

    command.upgrade(cfg, "head")

    with mig_engine.connect() as conn:
        tenants = conn.execute(
            text("SELECT name FROM tenants ORDER BY name")
        ).scalars().all()
        assert tenants == ["only-owned"]
        assert (
            conn.execute(
                text("SELECT COUNT(*) FROM collections WHERE tenant_id IS NULL")
            ).scalar_one()
            == 0
        )
