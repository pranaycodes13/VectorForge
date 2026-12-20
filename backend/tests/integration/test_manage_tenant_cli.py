import logging
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import Engine, select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

import scripts.manage_tenant as manage_tenant_module
from app.core.exceptions import (
    AuthenticationError,
    AuthorizationError,
    CollectionNotFoundError,
    CollectionValidationError,
    StorageError,
)
from app.core.vector import Vector
from app.database.models import ApiKeyRecord
from app.services import AuthService
from app.storage.repository import VectorRepository
from scripts.bootstrap_tenant import bootstrap_tenant, issue_api_key_for_tenant
from scripts.manage_tenant import (
    list_tenant_keys,
    main,
    revoke_api_key,
    set_tenant_active,
)


def test_list_keys_displays_safe_metadata_without_secrets_or_hashes(
    pg_session_factory: sessionmaker[Session],
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    _tenant, primary = bootstrap_tenant(
        "ws-list", "primary-key", session_factory=pg_session_factory
    )
    _tenant, secondary = issue_api_key_for_tenant(
        "ws-list", "secondary-key", session_factory=pg_session_factory
    )

    caplog.set_level(logging.INFO, logger="vectorforge.admin")
    exit_code = main(
        ["list-keys", "--tenant-name", "ws-list"],
        session_factory=pg_session_factory,
    )

    assert exit_code == 0
    captured = capsys.readouterr()
    assert primary.public_id in captured.out
    assert secondary.public_id in captured.out
    assert "primary-key" in captured.out
    assert "secondary-key" in captured.out
    assert "ACTIVE" in captured.out

    # Secrets and SHA-256 hashes must never appear in stdout, stderr, or logs.
    combined_output = f"{captured.out}\n{captured.err}\n{caplog.text}"
    for sensitive in (
        primary.full_key,
        primary.secret,
        primary.key_hash,
        secondary.full_key,
        secondary.secret,
        secondary.key_hash,
    ):
        assert sensitive not in combined_output


def test_revoke_key_invalidates_immediately_and_is_idempotent(
    pg_session_factory: sessionmaker[Session],
    capsys: pytest.CaptureFixture[str],
) -> None:
    _tenant, key_a = bootstrap_tenant(
        "ws-revoke", "key-a", session_factory=pg_session_factory
    )
    _tenant, key_b = issue_api_key_for_tenant(
        "ws-revoke", "key-b", session_factory=pg_session_factory
    )

    with pg_session_factory() as session:
        assert AuthService(session).authenticate(key_a.full_key).tenant_name == "ws-revoke"

    exit_code = main(
        [
            "revoke-key",
            "--tenant-name",
            "ws-revoke",
            "--public-id",
            key_a.public_id,
            "--confirm",
        ],
        session_factory=pg_session_factory,
    )
    assert exit_code == 0
    captured = capsys.readouterr()
    assert key_a.full_key not in captured.out
    assert key_a.secret not in captured.out
    assert key_a.key_hash not in captured.out

    with pg_session_factory() as session:
        with pytest.raises(AuthenticationError):
            AuthService(session).authenticate(key_a.full_key)
        assert AuthService(session).authenticate(key_b.full_key).tenant_name == "ws-revoke"
        first_revoked_at = session.execute(
            select(ApiKeyRecord.revoked_at).where(
                ApiKeyRecord.public_id == key_a.public_id
            )
        ).scalar_one()
        assert first_revoked_at is not None

    # Repeated revocation preserves original timestamp and exits 0.
    meta, changed = revoke_api_key(
        "ws-revoke",
        key_a.public_id,
        session_factory=pg_session_factory,
    )
    assert changed is False
    assert meta.is_revoked is True
    assert meta.revoked_at == first_revoked_at


def test_cannot_revoke_key_from_wrong_tenant_context(
    pg_session_factory: sessionmaker[Session],
    capsys: pytest.CaptureFixture[str],
) -> None:
    _t1, _key_a = bootstrap_tenant(
        "ws-owner-a", "key-a", session_factory=pg_session_factory
    )
    _t2, key_b = bootstrap_tenant(
        "ws-owner-b", "key-b", session_factory=pg_session_factory
    )

    exit_code = main(
        [
            "revoke-key",
            "--tenant-name",
            "ws-owner-a",
            "--public-id",
            key_b.public_id,
            "--confirm",
        ],
        session_factory=pg_session_factory,
    )
    assert exit_code != 0
    assert "not found" in capsys.readouterr().err.lower()

    with pg_session_factory() as session:
        assert (
            AuthService(session).authenticate(key_b.full_key).tenant_name
            == "ws-owner-b"
        )


def test_disable_and_enable_tenant_preserves_data_and_revoked_or_expired_keys(
    pg_session_factory: sessionmaker[Session],
) -> None:
    tenant, active_key = bootstrap_tenant(
        "ws-lifecycle", "active-key", session_factory=pg_session_factory
    )
    _tenant, revoked_key = issue_api_key_for_tenant(
        "ws-lifecycle", "revoked-key", session_factory=pg_session_factory
    )
    _tenant, expired_key = issue_api_key_for_tenant(
        "ws-lifecycle", "expired-key", session_factory=pg_session_factory
    )

    with pg_session_factory() as session:
        exp_row = session.execute(
            select(ApiKeyRecord).where(
                ApiKeyRecord.public_id == expired_key.public_id
            )
        ).scalar_one()
        exp_row.expires_at = datetime.now(UTC) - timedelta(minutes=5)

        repo = VectorRepository(session, tenant_id=tenant.id)
        repo.create_collection("docs", 3)
        repo.add_vector(
            "docs",
            Vector(id="doc-1", values=[1.0, 2.0, 3.0], metadata={"keep": True}),
        )
        session.commit()

    revoke_api_key(
        "ws-lifecycle",
        revoked_key.public_id,
        session_factory=pg_session_factory,
    )

    # Disable tenant: active key now rejected with AuthorizationError.
    assert (
        main(
            ["disable-tenant", "--tenant-name", "ws-lifecycle", "--confirm"],
            session_factory=pg_session_factory,
        )
        == 0
    )
    with pg_session_factory() as session, pytest.raises(AuthorizationError):
        AuthService(session).authenticate(active_key.full_key)

    # Enable tenant: only active_key works; revoked and expired remain invalid.
    assert (
        main(
            ["enable-tenant", "--tenant-name", "ws-lifecycle", "--confirm"],
            session_factory=pg_session_factory,
        )
        == 0
    )
    with pg_session_factory() as session:
        auth = AuthService(session)
        assert auth.authenticate(active_key.full_key).tenant_name == "ws-lifecycle"
        with pytest.raises(AuthenticationError):
            auth.authenticate(revoked_key.full_key)
        with pytest.raises(AuthenticationError):
            auth.authenticate(expired_key.full_key)

        repo = VectorRepository(session, tenant_id=tenant.id)
        fetched = repo.get_vector("docs", "doc-1")
        assert fetched.id == "doc-1"
        assert list(fetched.values) == [1.0, 2.0, 3.0]
        assert dict(fetched.metadata) == {"keep": True}


def test_mutations_require_confirm_and_dry_run_makes_no_changes(
    pg_session_factory: sessionmaker[Session],
    capsys: pytest.CaptureFixture[str],
) -> None:
    _tenant, key = bootstrap_tenant(
        "ws-dryrun", "key-1", session_factory=pg_session_factory
    )

    for argv in (
        [
            "revoke-key",
            "--tenant-name",
            "ws-dryrun",
            "--public-id",
            key.public_id,
        ],
        ["disable-tenant", "--tenant-name", "ws-dryrun"],
        ["enable-tenant", "--tenant-name", "ws-dryrun"],
    ):
        assert main(argv, session_factory=pg_session_factory) != 0
        assert "--confirm" in capsys.readouterr().err

    assert (
        main(
            [
                "revoke-key",
                "--tenant-name",
                "ws-dryrun",
                "--public-id",
                key.public_id,
                "--dry-run",
            ],
            session_factory=pg_session_factory,
        )
        == 0
    )
    assert "[DRY-RUN]" in capsys.readouterr().out

    assert (
        main(
            ["disable-tenant", "--tenant-name", "ws-dryrun", "--dry-run"],
            session_factory=pg_session_factory,
        )
        == 0
    )
    assert "[DRY-RUN]" in capsys.readouterr().out

    with pg_session_factory() as session:
        assert (
            AuthService(session).authenticate(key.full_key).tenant_name
            == "ws-dryrun"
        )


def test_missing_or_invalid_identifiers_fail_safely(
    pg_session_factory: sessionmaker[Session],
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert (
        main(
            ["list-keys", "--tenant-name", "does-not-exist"],
            session_factory=pg_session_factory,
        )
        != 0
    )
    assert "not found" in capsys.readouterr().err.lower()

    assert (
        main(
            ["disable-tenant", "--tenant-name", "does-not-exist", "--confirm"],
            session_factory=pg_session_factory,
        )
        != 0
    )

    with pytest.raises(CollectionValidationError):
        list_tenant_keys("  ", session_factory=pg_session_factory)

    with pytest.raises(CollectionValidationError):
        revoke_api_key(
            "ws", "not-hex", session_factory=pg_session_factory
        )

    with pytest.raises(CollectionNotFoundError):
        set_tenant_active(
            "missing", is_active=False, session_factory=pg_session_factory
        )


def test_db_failure_rolls_back_and_closes_session(
    pg_engine: Engine,
    pg_session_factory: sessionmaker[Session],
) -> None:
    _tenant, key = bootstrap_tenant(
        "ws-rollback", "key-1", session_factory=pg_session_factory
    )
    events: list[str] = []

    def failing_factory() -> Session:
        session = pg_session_factory()
        orig_rollback = session.rollback
        orig_close = session.close

        def fail_commit() -> None:
            events.append("commit_failed")
            raise OperationalError("SELECT 1", {}, RuntimeError("boom"))

        def track_rollback() -> None:
            events.append("rollback")
            orig_rollback()

        def track_close() -> None:
            events.append("close")
            orig_close()

        session.commit = fail_commit  # type: ignore[method-assign]
        session.rollback = track_rollback  # type: ignore[method-assign]
        session.close = track_close  # type: ignore[method-assign]
        return session

    with pytest.raises(StorageError, match="Failed to update tenant status"):
        set_tenant_active(
            "ws-rollback",
            is_active=False,
            session_factory=failing_factory,
        )

    assert events == ["commit_failed", "rollback", "close"]

    with pg_engine.connect() as conn:
        is_active = conn.execute(
            text("SELECT is_active FROM tenants WHERE name = 'ws-rollback'")
        ).scalar_one()
        assert is_active is True

    with pg_session_factory() as session:
        assert (
            AuthService(session).authenticate(key.full_key).tenant_name
            == "ws-rollback"
        )


def test_manage_tenant_uses_explicit_database_url_without_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        manage_tenant_module,
        "get_default_session_factory",
        lambda: (_ for _ in ()).throw(
            StorageError("Environment variable 'DATABASE_URL' is not configured")
        ),
    )
    with pytest.raises(StorageError, match="DATABASE_URL"):
        list_tenant_keys("any-tenant")
