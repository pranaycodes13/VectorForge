import asyncio
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text
from sqlalchemy.orm import Session, sessionmaker

from alembic import command
from app.api.dependencies import get_auth_session_factory, get_db
from app.core.redis import create_redis_client
from app.database.session import create_db_engine, create_session_factory
from app.main import create_app
from app.services.rate_limit_service import RateLimitService
from scripts.bootstrap_tenant import bootstrap_tenant
from tests.isolation import (
    cleanup_redis_prefix,
    create_test_redis_client,
    generate_test_redis_prefix,
    get_validated_test_database_url,
)

_BACKEND_DIR = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def pg_iso_engine() -> Iterator[Engine]:
    """Create a migrated PostgreSQL engine for test-isolation verification."""
    test_db_url = get_validated_test_database_url("TEST_DATABASE_URL")
    alembic_cfg = Config(str(_BACKEND_DIR / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(_BACKEND_DIR / "alembic"))
    alembic_cfg.set_main_option("sqlalchemy.url", test_db_url)
    command.upgrade(alembic_cfg, "head")

    engine = create_db_engine(test_db_url)
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture(scope="module")
def pg_iso_session_factory(pg_iso_engine: Engine) -> sessionmaker[Session]:
    """Session factory bound to the PostgreSQL test database."""
    return create_session_factory(pg_iso_engine)


@pytest.fixture(autouse=True)
def clean_iso_tables(pg_iso_engine: Engine) -> None:
    """Truncate PostgreSQL tables between test-isolation tests."""
    with pg_iso_engine.begin() as connection:
        connection.execute(
            text("TRUNCATE TABLE vectors, collections, api_keys, tenants CASCADE")
        )


def test_isolated_app_uses_test_redis_db_unique_prefix_and_targeted_cleanup(
    pg_iso_session_factory: sessionmaker[Session],
    isolated_app_factory,
    test_redis_url: str,
    test_redis_prefix: str,
):
    application = isolated_app_factory()
    assert application.state.redis_url == test_redis_url
    assert application.state.rate_limit_key_prefix == test_redis_prefix
    assert test_redis_prefix.startswith("vftest_")

    def _override_get_db() -> Iterator[Session]:
        session = pg_iso_session_factory()
        try:
            yield session
        finally:
            session.close()

    application.dependency_overrides[get_db] = _override_get_db
    application.dependency_overrides[get_auth_session_factory] = lambda: (
        pg_iso_session_factory
    )
    _, issued = bootstrap_tenant(
        f"iso-ws-{uuid.uuid4().hex[:8]}",
        "iso-key",
        session_factory=pg_iso_session_factory,
    )

    sibling_prefix = generate_test_redis_prefix()
    sibling_key = f"{sibling_prefix}:keep"
    try:
        async def _seed_sibling() -> None:
            rc = create_test_redis_client(test_redis_url)
            try:
                await rc.set(sibling_key, "1", ex=60)
            finally:
                await rc.aclose()

        asyncio.run(_seed_sibling())

        with TestClient(application) as client:
            assert (
                client.app.state.redis.connection_pool.connection_kwargs["db"]
                == 1
            )
            resp = client.get(
                "/collections",
                headers={"Authorization": f"Bearer {issued.full_key}"},
            )
            assert resp.status_code == 200

        async def _inspect_before_cleanup() -> list[str]:
            rc = create_test_redis_client(test_redis_url)
            try:
                return [
                    k
                    async for k in rc.scan_iter(match=f"{test_redis_prefix}:*")
                ]
            finally:
                await rc.aclose()

        created_keys = asyncio.run(_inspect_before_cleanup())
        assert created_keys
        assert all(k.startswith(f"{test_redis_prefix}:") for k in created_keys)

        # Clean only test_redis_prefix; sibling_prefix must remain untouched.
        deleted = cleanup_redis_prefix(test_redis_url, test_redis_prefix)
        assert deleted == len(created_keys)

        async def _verify_sibling_preserved() -> tuple[list[str], str | None]:
            rc = create_test_redis_client(test_redis_url)
            try:
                left = [
                    k
                    async for k in rc.scan_iter(match=f"{test_redis_prefix}:*")
                ]
                sib = await rc.get(sibling_key)
                return left, sib
            finally:
                await rc.aclose()

        leftover, sib_val = asyncio.run(_verify_sibling_preserved())
        assert leftover == []
        assert sib_val == "1"
    finally:
        application.dependency_overrides.clear()
        cleanup_redis_prefix(test_redis_url, sibling_prefix)


def test_runtime_guard_blocks_dev_redis_db0_and_default_vf_prefix_before_io(
    test_redis_url: str,
    monkeypatch,
):
    # Attempting to open a client to dev Redis DB 0 is blocked before socket I/O.
    with pytest.raises(RuntimeError, match="DB 0"):
        create_redis_client("redis://127.0.0.1:6380/0")

    # Even with explicit local fallback opt-in, an un-isolated create_app()
    # is blocked by the runtime DB 0 guard at lifespan before socket I/O.
    monkeypatch.setenv("VECTORFORGE_ENVIRONMENT", "local")
    monkeypatch.setenv("VECTORFORGE_ALLOW_LOCAL_REDIS_DEFAULT", "true")
    monkeypatch.delenv("VECTORFORGE_REDIS_URL", raising=False)
    unisolated = create_app()
    with pytest.raises(RuntimeError, match="DB 0"), TestClient(unisolated):
        pass

    # Attempting to construct RateLimitService with default 'vf' on real Redis
    # is rejected before script execution.
    async def _check_prefix_guard() -> None:
        rc = create_test_redis_client(test_redis_url)
        try:
            with pytest.raises(RuntimeError, match="default 'vf'"):
                RateLimitService(rc, key_prefix="vf")
        finally:
            await rc.aclose()

    asyncio.run(_check_prefix_guard())
