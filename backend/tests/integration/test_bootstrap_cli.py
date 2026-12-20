import importlib
import re

import pytest
from sqlalchemy import Engine, select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

import app.database.session as session_module
from app.core.exceptions import (
    CollectionNotFoundError,
    CollectionValidationError,
    DuplicateCollectionError,
    StorageError,
)
from app.database.models import ApiKeyRecord, TenantRecord
from app.services import AuthService
from scripts.bootstrap_tenant import (
    bootstrap_tenant,
    issue_api_key_for_tenant,
    main,
)


def test_importing_bootstrap_module_performs_no_db_writes(
    pg_engine: Engine,
    monkeypatch,
):
    def fail_default_factory():
        raise AssertionError("Import must not access default session factory")

    monkeypatch.setattr(
        session_module, "get_default_session_factory", fail_default_factory
    )
    import scripts.bootstrap_tenant as mod

    importlib.reload(mod)

    with pg_engine.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM tenants")).scalar_one() == 0
        assert conn.execute(text("SELECT COUNT(*) FROM api_keys")).scalar_one() == 0


def test_bootstrap_cli_creates_tenant_key_prints_once_and_authenticates(
    pg_session_factory: sessionmaker[Session],
    capsys,
):
    closed_sessions: list[bool] = []

    def tracked_factory():
        session = pg_session_factory()
        orig_close = session.close

        def tracked_close():
            closed_sessions.append(True)
            orig_close()

        session.close = tracked_close  # type: ignore[method-assign]
        return session

    exit_code = main(
        ["--tenant-name", "ws-alpha", "--key-name", "init-key"],
        session_factory=tracked_factory,
    )

    assert exit_code == 0
    assert closed_sessions == [True]

    captured = capsys.readouterr()
    assert captured.err == ""
    assert "WARNING:" in captured.out

    key_matches = re.findall(r"vf_[0-9a-f]{32}\.[A-Za-z0-9_-]+", captured.out)
    assert len(key_matches) == 1
    issued_full_key = key_matches[0]

    with pg_session_factory() as session:
        tenant = session.execute(
            select(TenantRecord).where(TenantRecord.name == "ws-alpha")
        ).scalar_one()
        api_key = session.execute(
            select(ApiKeyRecord).where(ApiKeyRecord.tenant_id == tenant.id)
        ).scalar_one()
        assert api_key.name == "init-key"
        assert api_key.key_hash not in issued_full_key
        assert len(api_key.key_hash) == 64

        auth_ctx = AuthService(session).authenticate(issued_full_key)
        assert auth_ctx.tenant_id == tenant.id
        assert auth_ctx.tenant_name == "ws-alpha"
        assert auth_ctx.api_key_id == api_key.id


def test_bootstrap_cli_rejects_duplicate_tenant_and_invalid_names(
    pg_session_factory: sessionmaker[Session],
    capsys,
):
    bootstrap_tenant(
        "existing-ws", "first-key", session_factory=pg_session_factory
    )

    exit_dup = main(
        ["--tenant-name", "existing-ws", "--key-name", "second-key"],
        session_factory=pg_session_factory,
    )
    assert exit_dup == 1
    captured = capsys.readouterr()
    assert "vf_" not in captured.out
    assert "vf_" not in captured.err
    assert "already exists" in captured.err

    for bad_args in (
        ["--tenant-name", "   ", "--key-name", "k1"],
        ["--tenant-name", "ws", "--key-name", "   "],
    ):
        assert main(bad_args, session_factory=pg_session_factory) == 1
        err_out = capsys.readouterr()
        assert "vf_" not in err_out.out

    with pg_session_factory() as session:
        tenants = session.execute(select(TenantRecord)).scalars().all()
        keys = session.execute(select(ApiKeyRecord)).scalars().all()
        assert len(tenants) == 1
        assert len(keys) == 1


def test_bootstrap_cli_prints_no_key_when_commit_fails_and_closes_session(
    pg_session_factory: sessionmaker[Session],
    capsys,
):
    closed_sessions: list[bool] = []
    rolled_back: list[bool] = []

    def failing_commit_factory():
        session = pg_session_factory()
        orig_close = session.close
        orig_rollback = session.rollback

        def tracked_close():
            closed_sessions.append(True)
            orig_close()

        def tracked_rollback():
            rolled_back.append(True)
            orig_rollback()

        def fail_commit():
            raise OperationalError("COMMIT", {}, Exception("db failed"))

        session.commit = fail_commit  # type: ignore[method-assign]
        session.rollback = tracked_rollback  # type: ignore[method-assign]
        session.close = tracked_close  # type: ignore[method-assign]
        return session

    exit_code = main(
        ["--tenant-name", "fail-ws", "--key-name", "k1"],
        session_factory=failing_commit_factory,
    )

    assert exit_code == 1
    assert closed_sessions == [True]
    assert rolled_back == [True]

    captured = capsys.readouterr()
    assert captured.out == ""
    assert "vf_" not in captured.err
    assert "Failed to bootstrap tenant" in captured.err

    with pg_session_factory() as check_session:
        assert (
            check_session.execute(select(TenantRecord)).scalars().all() == []
        )
        assert (
            check_session.execute(select(ApiKeyRecord)).scalars().all() == []
        )

    with pytest.raises(CollectionValidationError):
        bootstrap_tenant("", "k1", session_factory=pg_session_factory)

    bootstrap_tenant("dup-ws", "k1", session_factory=pg_session_factory)
    with pytest.raises(DuplicateCollectionError):
        bootstrap_tenant("dup-ws", "k2", session_factory=pg_session_factory)

    with pytest.raises(StorageError):
        bootstrap_tenant(
            "storage-err-ws", "k1", session_factory=failing_commit_factory
        )


def test_bootstrap_cli_issues_key_for_existing_tenant_and_rejects_missing(
    pg_session_factory: sessionmaker[Session],
    capsys,
):
    tenant, first_key = bootstrap_tenant(
        "multi-key-ws", "primary", session_factory=pg_session_factory
    )
    capsys.readouterr()

    exit_ok = main(
        [
            "--existing-tenant-name",
            "multi-key-ws",
            "--key-name",
            "secondary",
        ],
        session_factory=pg_session_factory,
    )
    assert exit_ok == 0
    captured = capsys.readouterr()
    assert "API key issued for tenant: multi-key-ws" in captured.out
    assert "WARNING:" in captured.out

    matches = re.findall(r"vf_[0-9a-f]{32}\.[A-Za-z0-9_-]+", captured.out)
    assert len(matches) == 1
    second_key = matches[0]
    assert second_key != first_key.full_key

    with pg_session_factory() as session:
        ctx_1 = AuthService(session).authenticate(first_key.full_key)
        ctx_2 = AuthService(session).authenticate(second_key)
        assert ctx_1.tenant_id == tenant.id
        assert ctx_2.tenant_id == tenant.id
        assert ctx_1.api_key_id != ctx_2.api_key_id

    exit_missing = main(
        [
            "--existing-tenant-name",
            "nonexistent-ws",
            "--key-name",
            "orphan",
        ],
        session_factory=pg_session_factory,
    )
    assert exit_missing == 1
    err_capture = capsys.readouterr()
    assert "vf_" not in err_capture.out
    assert "not found" in err_capture.err

    with pytest.raises(CollectionNotFoundError):
        issue_api_key_for_tenant(
            "nonexistent-ws",
            "orphan",
            session_factory=pg_session_factory,
        )
