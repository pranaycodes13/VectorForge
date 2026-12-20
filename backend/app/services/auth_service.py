from collections.abc import Callable
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.exceptions import (
    AuthenticationError,
    AuthorizationError,
    StorageError,
)
from app.database.models import ApiKeyRecord, TenantRecord
from app.security.api_keys import parse_api_key, verify_api_secret
from app.security.models import AuthenticatedTenant


class AuthService:
    """Verifies tenant-scoped API keys against PostgreSQL records."""

    def __init__(
        self,
        session: Session,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._session = session
        self._clock = clock or (lambda: datetime.now(UTC))

    def authenticate(self, presented_key: str) -> AuthenticatedTenant:
        """Validate a presented bearer key and resolve its owning tenant."""
        parsed = parse_api_key(presented_key)

        stmt = (
            select(ApiKeyRecord, TenantRecord)
            .join(TenantRecord, ApiKeyRecord.tenant_id == TenantRecord.id)
            .where(ApiKeyRecord.public_id == parsed.public_id)
        )
        try:
            row = self._session.execute(stmt).one_or_none()
        except SQLAlchemyError as exc:
            raise StorageError("Failed to authenticate API key") from exc

        if row is None:
            raise AuthenticationError("Invalid or expired API key")

        api_key_record, tenant_record = row

        try:
            secret_valid = verify_api_secret(
                parsed.secret,
                api_key_record.key_hash,
            )
        except ValueError as exc:
            raise StorageError("Corrupted stored API key hash") from exc

        if not secret_valid:
            raise AuthenticationError("Invalid or expired API key")

        if api_key_record.revoked_at is not None:
            raise AuthenticationError("Invalid or expired API key")

        if api_key_record.expires_at is not None:
            expires_at = api_key_record.expires_at
            if expires_at.tzinfo is None:
                expires_at = expires_at.replace(tzinfo=UTC)
            else:
                expires_at = expires_at.astimezone(UTC)

            if expires_at <= self._clock():
                raise AuthenticationError("Invalid or expired API key")

        if not tenant_record.is_active:
            raise AuthorizationError("Tenant account is disabled")

        return AuthenticatedTenant(
            tenant_id=tenant_record.id,
            tenant_name=tenant_record.name,
            api_key_id=api_key_record.id,
        )
