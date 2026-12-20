from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from app.core.exceptions import (
    AuthenticationError,
    AuthorizationError,
    StorageError,
)
from app.database.models import ApiKeyRecord, TenantRecord
from app.security import AuthenticatedTenant, generate_api_key
from app.services import AuthService


def _insert_tenant_and_key(
    session: Session,
    *,
    tenant_name: str = "acme",
    is_active: bool = True,
    key_name: str = "default-key",
    expires_at: datetime | None = None,
    revoked_at: datetime | None = None,
) -> tuple[TenantRecord, ApiKeyRecord, str]:
    tenant = TenantRecord(name=tenant_name, is_active=is_active)
    session.add(tenant)
    session.flush()

    issued = generate_api_key()
    key = ApiKeyRecord(
        tenant_id=tenant.id,
        public_id=issued.public_id,
        key_hash=issued.key_hash,
        name=key_name,
        expires_at=expires_at,
        revoked_at=revoked_at,
    )
    session.add(key)
    session.commit()
    return tenant, key, issued.full_key


def test_authenticate_valid_key_and_multiple_keys_per_tenant(
    pg_engine: Engine,
    pg_session_factory: sessionmaker[Session],
):
    with pg_session_factory() as session:
        tenant, key_1, full_key_1 = _insert_tenant_and_key(
            session, tenant_name="workspace-1", key_name="ingest"
        )
        issued_2 = generate_api_key()
        key_2 = ApiKeyRecord(
            tenant_id=tenant.id,
            public_id=issued_2.public_id,
            key_hash=issued_2.key_hash,
            name="search",
            expires_at=datetime.now(UTC) + timedelta(hours=1),
        )
        session.add(key_2)
        session.commit()

        tenant_id = tenant.id
        key_1_id = key_1.id
        key_2_id = key_2.id

    # Verify DB stores hash only, never raw secret or full key.
    with pg_engine.connect() as conn:
        hashes = conn.execute(
            text("SELECT key_hash FROM api_keys ORDER BY name")
        ).scalars().all()
        assert all(len(h) == 64 for h in hashes)
        assert full_key_1 not in hashes
        assert issued_2.full_key not in hashes
        assert issued_2.secret not in hashes

    with pg_session_factory() as session:
        service = AuthService(session)
        ctx_1 = service.authenticate(full_key_1)
        ctx_2 = service.authenticate(issued_2.full_key)

        assert isinstance(ctx_1, AuthenticatedTenant)
        assert ctx_1.tenant_id == tenant_id
        assert ctx_1.tenant_name == "workspace-1"
        assert ctx_1.api_key_id == key_1_id

        assert ctx_2.tenant_id == tenant_id
        assert ctx_2.tenant_name == "workspace-1"
        assert ctx_2.api_key_id == key_2_id


def test_authenticate_rejects_unknown_public_id_and_wrong_secret_uniformly(
    pg_session_factory: sessionmaker[Session],
):
    with pg_session_factory() as session:
        _, _, valid_key = _insert_tenant_and_key(session)

    unknown_key = generate_api_key().full_key
    public_part, _ = valid_key.split(".", 1)
    wrong_secret_key = f"{public_part}.wrong-secret-value-123456"

    with pg_session_factory() as session:
        service = AuthService(session)

        with pytest.raises(AuthenticationError) as unknown_exc:
            service.authenticate(unknown_key)

        with pytest.raises(AuthenticationError) as wrong_exc:
            service.authenticate(wrong_secret_key)

        assert str(unknown_exc.value) == str(wrong_exc.value)
        assert unknown_key not in str(unknown_exc.value)
        assert "wrong-secret-value-123456" not in str(wrong_exc.value)


def test_authenticate_rejects_revoked_and_expired_keys_with_clock(
    pg_session_factory: sessionmaker[Session],
):
    fixed_now = datetime(2026, 12, 12, 12, 0, 0, tzinfo=UTC)

    with pg_session_factory() as session:
        tenant = TenantRecord(name="timed-tenant")
        session.add(tenant)
        session.flush()

        revoked_issued = generate_api_key()
        expired_issued = generate_api_key()
        boundary_issued = generate_api_key()
        valid_issued = generate_api_key()

        session.add_all(
            [
                ApiKeyRecord(
                    tenant_id=tenant.id,
                    public_id=revoked_issued.public_id,
                    key_hash=revoked_issued.key_hash,
                    name="revoked",
                    revoked_at=fixed_now - timedelta(minutes=5),
                ),
                ApiKeyRecord(
                    tenant_id=tenant.id,
                    public_id=expired_issued.public_id,
                    key_hash=expired_issued.key_hash,
                    name="expired",
                    expires_at=fixed_now - timedelta(seconds=1),
                ),
                ApiKeyRecord(
                    tenant_id=tenant.id,
                    public_id=boundary_issued.public_id,
                    key_hash=boundary_issued.key_hash,
                    name="boundary",
                    expires_at=fixed_now,
                ),
                ApiKeyRecord(
                    tenant_id=tenant.id,
                    public_id=valid_issued.public_id,
                    key_hash=valid_issued.key_hash,
                    name="future",
                    expires_at=fixed_now + timedelta(seconds=1),
                ),
            ]
        )
        session.commit()

    with pg_session_factory() as session:
        service = AuthService(session, clock=lambda: fixed_now)

        for rejected in (
            revoked_issued.full_key,
            expired_issued.full_key,
            boundary_issued.full_key,
        ):
            with pytest.raises(AuthenticationError) as exc_info:
                service.authenticate(rejected)
            assert rejected not in str(exc_info.value)

        ok = service.authenticate(valid_issued.full_key)
        assert ok.tenant_name == "timed-tenant"


def test_authenticate_rejects_disabled_tenant_with_authorization_error(
    pg_session_factory: sessionmaker[Session],
):
    with pg_session_factory() as session:
        _, _, full_key = _insert_tenant_and_key(
            session, tenant_name="suspended", is_active=False
        )

    with pg_session_factory() as session:
        with pytest.raises(AuthorizationError) as exc_info:
            AuthService(session).authenticate(full_key)
        assert full_key not in str(exc_info.value)


def test_auth_service_does_not_commit_rollback_or_close_caller_session(
    pg_session_factory: sessionmaker[Session],
):
    with pg_session_factory() as session:
        _, _, full_key = _insert_tenant_and_key(session)

    session = pg_session_factory()
    commit_calls = 0
    rollback_calls = 0
    close_calls = 0
    orig_commit = session.commit
    orig_rollback = session.rollback
    orig_close = session.close

    session.commit = lambda: (_ for _ in ()).throw(AssertionError("no commit"))  # type: ignore[method-assign]
    session.rollback = lambda: (_ for _ in ()).throw(AssertionError("no rollback"))  # type: ignore[method-assign]
    session.close = lambda: (_ for _ in ()).throw(AssertionError("no close"))  # type: ignore[method-assign]

    try:
        ctx = AuthService(session).authenticate(full_key)
        assert ctx.tenant_name == "acme"
        assert commit_calls == 0
        assert rollback_calls == 0
        assert close_calls == 0
    finally:
        session.commit = orig_commit  # type: ignore[method-assign]
        session.rollback = orig_rollback  # type: ignore[method-assign]
        session.close = orig_close  # type: ignore[method-assign]
        session.close()


def test_auth_service_translates_sqlalchemy_errors_into_storage_error(
    pg_session_factory: sessionmaker[Session],
):
    issued = generate_api_key()
    session = pg_session_factory()
    orig_err = OperationalError("SELECT 1", {}, Exception("db down"))

    def fail_execute(*_args, **_kwargs):
        raise orig_err

    session.execute = fail_execute  # type: ignore[method-assign]
    try:
        with pytest.raises(StorageError) as exc_info:
            AuthService(session).authenticate(issued.full_key)
        assert exc_info.value.__cause__ is orig_err
        assert issued.full_key not in str(exc_info.value)
        assert issued.secret not in str(exc_info.value)
    finally:
        session.close()
