import uuid
from pathlib import Path

import pytest
from alembic.config import Config
from sqlalchemy import Engine, text
from sqlalchemy.orm import Session, sessionmaker

from alembic import command
from app.database.models import TenantRecord
from app.database.session import (
    create_db_engine,
    create_session_factory,
)
from tests.isolation import get_validated_test_database_url

_BACKEND_DIR = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="session")
def test_database_url() -> str:
    """Resolve the dedicated PostgreSQL test database URL."""
    return get_validated_test_database_url("TEST_DATABASE_URL")


@pytest.fixture(scope="session")
def pg_engine(test_database_url: str) -> Engine:
    """Create a PostgreSQL engine and apply Alembic migrations for tests."""
    alembic_cfg = Config(str(_BACKEND_DIR / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(_BACKEND_DIR / "alembic"))
    alembic_cfg.set_main_option("sqlalchemy.url", test_database_url)
    command.upgrade(alembic_cfg, "head")

    engine = create_db_engine(test_database_url)
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture(scope="session")
def pg_session_factory(pg_engine: Engine) -> sessionmaker[Session]:
    """Provide a session factory bound to the migrated test database."""
    return create_session_factory(pg_engine)


@pytest.fixture(autouse=True)
def clean_tables(pg_engine: Engine) -> None:
    """Ensure each integration test runs against clean PostgreSQL tables."""
    with pg_engine.begin() as connection:
        connection.execute(
            text("TRUNCATE TABLE vectors, collections, api_keys, tenants CASCADE")
        )


@pytest.fixture
def pg_tenant(pg_session_factory: sessionmaker[Session]) -> TenantRecord:
    """Create a dedicated active tenant for PostgreSQL integration tests."""
    with pg_session_factory() as session:
        tenant = TenantRecord(name=f"test-tenant-{uuid.uuid4().hex[:8]}")
        session.add(tenant)
        session.commit()
        return tenant
