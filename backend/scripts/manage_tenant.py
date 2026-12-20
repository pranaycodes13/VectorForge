import argparse
import re
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.core.exceptions import (
    CollectionNotFoundError,
    CollectionValidationError,
    StorageError,
)
from app.core.logging import get_logger
from app.database.models import ApiKeyRecord, TenantRecord
from app.database.session import get_default_session_factory

_PUBLIC_ID_PATTERN = re.compile(r"^[0-9a-f]{32}$")
_admin_logger = get_logger("admin")


@dataclass(frozen=True, slots=True)
class ApiKeyMetadata:
    """Safe, non-secret metadata describing a persisted API key."""

    tenant_name: str
    public_id: str
    name: str
    created_at: datetime
    expires_at: datetime | None
    is_revoked: bool
    revoked_at: datetime | None


@dataclass(frozen=True, slots=True)
class TenantStatusResult:
    """Outcome of a tenant activation-state command."""

    tenant_name: str
    is_active: bool
    changed: bool
    dry_run: bool


def _validate_tenant_name(tenant_name: object) -> str:
    if (
        not isinstance(tenant_name, str)
        or not tenant_name.strip()
        or tenant_name != tenant_name.strip()
    ):
        raise CollectionValidationError(
            "Tenant name must be a non-empty string without leading/trailing whitespace"
        )
    return tenant_name


def _validate_public_id(public_id: object) -> str:
    if not isinstance(public_id, str) or not _PUBLIC_ID_PATTERN.fullmatch(
        public_id
    ):
        raise CollectionValidationError(
            "API key public_id must be a 32-character lowercase hexadecimal string"
        )
    return public_id


def _resolve_session_factory(
    session_factory: sessionmaker[Session] | Callable[[], Session] | None,
) -> sessionmaker[Session] | Callable[[], Session]:
    return session_factory or get_default_session_factory()


def list_tenant_keys(
    tenant_name: str,
    *,
    session_factory: sessionmaker[Session] | Callable[[], Session] | None = None,
) -> list[ApiKeyMetadata]:
    """List safe API-key metadata for one named tenant without reading hashes."""
    validated_tenant = _validate_tenant_name(tenant_name)
    factory = _resolve_session_factory(session_factory)
    session = factory()
    try:
        tenant = session.execute(
            select(TenantRecord).where(TenantRecord.name == validated_tenant)
        ).scalar_one_or_none()
        if tenant is None:
            raise CollectionNotFoundError(
                f"Tenant '{validated_tenant}' not found"
            )

        rows = session.execute(
            select(
                ApiKeyRecord.public_id,
                ApiKeyRecord.name,
                ApiKeyRecord.created_at,
                ApiKeyRecord.expires_at,
                ApiKeyRecord.revoked_at,
            )
            .where(ApiKeyRecord.tenant_id == tenant.id)
            .order_by(ApiKeyRecord.created_at.asc(), ApiKeyRecord.public_id.asc())
        ).all()

        _admin_logger.info(
            "admin.api_keys.listed",
            extra={
                "event": "admin.api_keys.listed",
                "tenant_name": validated_tenant,
                "key_count": len(rows),
            },
        )
        return [
            ApiKeyMetadata(
                tenant_name=tenant.name,
                public_id=row.public_id,
                name=row.name,
                created_at=row.created_at,
                expires_at=row.expires_at,
                is_revoked=row.revoked_at is not None,
                revoked_at=row.revoked_at,
            )
            for row in rows
        ]
    except CollectionNotFoundError:
        raise
    except SQLAlchemyError as exc:
        raise StorageError("Failed to list tenant API keys") from exc
    finally:
        session.close()


def revoke_api_key(
    tenant_name: str,
    public_id: str,
    *,
    dry_run: bool = False,
    clock: Callable[[], datetime] | None = None,
    session_factory: sessionmaker[Session] | Callable[[], Session] | None = None,
) -> tuple[ApiKeyMetadata, bool]:
    """Revoke one API key belonging to ``tenant_name`` and return (metadata, changed)."""
    validated_tenant = _validate_tenant_name(tenant_name)
    validated_public_id = _validate_public_id(public_id)
    now_fn = clock or (lambda: datetime.now(UTC))

    factory = _resolve_session_factory(session_factory)
    session = factory()
    try:
        tenant = session.execute(
            select(TenantRecord).where(TenantRecord.name == validated_tenant)
        ).scalar_one_or_none()
        if tenant is None:
            raise CollectionNotFoundError(
                f"Tenant '{validated_tenant}' not found"
            )

        record = session.execute(
            select(ApiKeyRecord).where(
                ApiKeyRecord.tenant_id == tenant.id,
                ApiKeyRecord.public_id == validated_public_id,
            )
        ).scalar_one_or_none()
        if record is None:
            raise CollectionNotFoundError(
                f"API key '{validated_public_id}' not found for tenant '{validated_tenant}'"
            )

        already_revoked = record.revoked_at is not None
        if already_revoked or dry_run:
            _admin_logger.info(
                "admin.api_key.revoke_checked",
                extra={
                    "event": "admin.api_key.revoke_checked",
                    "tenant_name": validated_tenant,
                    "public_id": validated_public_id,
                    "already_revoked": already_revoked,
                    "dry_run": dry_run,
                },
            )
            return (
                ApiKeyMetadata(
                    tenant_name=tenant.name,
                    public_id=record.public_id,
                    name=record.name,
                    created_at=record.created_at,
                    expires_at=record.expires_at,
                    is_revoked=already_revoked,
                    revoked_at=record.revoked_at,
                ),
                (not already_revoked and not dry_run),
            )

        record.revoked_at = now_fn()
        session.commit()
        _admin_logger.info(
            "admin.api_key.revoked",
            extra={
                "event": "admin.api_key.revoked",
                "tenant_name": validated_tenant,
                "public_id": validated_public_id,
            },
        )
        return (
            ApiKeyMetadata(
                tenant_name=tenant.name,
                public_id=record.public_id,
                name=record.name,
                created_at=record.created_at,
                expires_at=record.expires_at,
                is_revoked=True,
                revoked_at=record.revoked_at,
            ),
            True,
        )
    except (CollectionNotFoundError, CollectionValidationError):
        session.rollback()
        raise
    except SQLAlchemyError as exc:
        session.rollback()
        raise StorageError("Failed to revoke API key") from exc
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def set_tenant_active(
    tenant_name: str,
    *,
    is_active: bool,
    dry_run: bool = False,
    session_factory: sessionmaker[Session] | Callable[[], Session] | None = None,
) -> TenantStatusResult:
    """Enable or disable a tenant without deleting data or resetting revoked keys."""
    validated_tenant = _validate_tenant_name(tenant_name)
    factory = _resolve_session_factory(session_factory)
    session = factory()
    try:
        tenant = session.execute(
            select(TenantRecord).where(TenantRecord.name == validated_tenant)
        ).scalar_one_or_none()
        if tenant is None:
            raise CollectionNotFoundError(
                f"Tenant '{validated_tenant}' not found"
            )

        would_change = tenant.is_active != is_active
        if dry_run or not would_change:
            _admin_logger.info(
                "admin.tenant.status_checked",
                extra={
                    "event": "admin.tenant.status_checked",
                    "tenant_name": validated_tenant,
                    "target_active": is_active,
                    "current_active": tenant.is_active,
                    "dry_run": dry_run,
                },
            )
            return TenantStatusResult(
                tenant_name=tenant.name,
                is_active=tenant.is_active,
                changed=False,
                dry_run=dry_run,
            )

        tenant.is_active = is_active
        session.commit()
        event_name = (
            "admin.tenant.enabled" if is_active else "admin.tenant.disabled"
        )
        _admin_logger.info(
            event_name,
            extra={
                "event": event_name,
                "tenant_name": validated_tenant,
                "is_active": tenant.is_active,
            },
        )
        return TenantStatusResult(
            tenant_name=tenant.name,
            is_active=tenant.is_active,
            changed=True,
            dry_run=False,
        )
    except (CollectionNotFoundError, CollectionValidationError):
        session.rollback()
        raise
    except SQLAlchemyError as exc:
        session.rollback()
        raise StorageError("Failed to update tenant status") from exc
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def _format_timestamp(value: datetime | None) -> str:
    if value is None:
        return "none"
    return value.astimezone(UTC).isoformat()


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Administrative CLI for listing API-key metadata, revoking keys, "
            "and enabling/disabling VectorForge tenants."
        ),
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    list_parser = subparsers.add_parser(
        "list-keys",
        help="List safe API-key metadata for a tenant.",
    )
    list_parser.add_argument(
        "--tenant-name",
        required=True,
        help="Exact tenant name to inspect.",
    )

    revoke_parser = subparsers.add_parser(
        "revoke-key",
        help="Revoke an API key by public ID.",
    )
    revoke_parser.add_argument(
        "--tenant-name",
        required=True,
        help="Exact tenant name owning the API key.",
    )
    revoke_parser.add_argument(
        "--public-id",
        required=True,
        help="32-character hex public identifier of the API key.",
    )
    revoke_parser.add_argument(
        "--confirm",
        action="store_true",
        help="Explicitly confirm key revocation.",
    )
    revoke_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview revocation without modifying the database.",
    )

    for cmd_name, help_text in (
        ("disable-tenant", "Disable a tenant without deleting its data."),
        ("enable-tenant", "Re-enable a previously disabled tenant."),
    ):
        tenant_parser = subparsers.add_parser(cmd_name, help=help_text)
        tenant_parser.add_argument(
            "--tenant-name",
            required=True,
            help="Exact tenant name to update.",
        )
        tenant_parser.add_argument(
            "--confirm",
            action="store_true",
            help="Explicitly confirm the tenant state change.",
        )
        tenant_parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Preview the change without modifying the database.",
        )

    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    session_factory: sessionmaker[Session] | Callable[[], Session] | None = None,
) -> int:
    """CLI entrypoint for tenant and API-key administration."""
    args = _build_parser().parse_args(list(argv) if argv is not None else None)

    try:
        if args.command == "list-keys":
            keys = list_tenant_keys(
                args.tenant_name,
                session_factory=session_factory,
            )
            if not keys:
                print(f"No API keys found for tenant: {args.tenant_name}")
                return 0
            print(f"API keys for tenant '{args.tenant_name}':")
            for item in keys:
                status = "REVOKED" if item.is_revoked else "ACTIVE"
                print(
                    f"- public_id={item.public_id} | name={item.name} | "
                    f"status={status} | created_at={_format_timestamp(item.created_at)} | "
                    f"expires_at={_format_timestamp(item.expires_at)} | "
                    f"revoked_at={_format_timestamp(item.revoked_at)}"
                )
            return 0

        if not args.dry_run and not args.confirm:
            print(
                f"Error: '{args.command}' modifies database state; pass --confirm or --dry-run.",
                file=sys.stderr,
            )
            return 2

        if args.command == "revoke-key":
            metadata, changed = revoke_api_key(
                args.tenant_name,
                args.public_id,
                dry_run=args.dry_run,
                session_factory=session_factory,
            )
            if args.dry_run:
                state_desc = (
                    "already revoked" if metadata.is_revoked else "would revoke"
                )
                print(
                    f"[DRY-RUN] tenant={metadata.tenant_name} "
                    f"public_id={metadata.public_id} status={state_desc}"
                )
            elif changed:
                print(
                    f"Revoked API key public_id={metadata.public_id} "
                    f"for tenant={metadata.tenant_name} "
                    f"revoked_at={_format_timestamp(metadata.revoked_at)}"
                )
            else:
                print(
                    f"API key public_id={metadata.public_id} for tenant={metadata.tenant_name} "
                    f"was already revoked at {_format_timestamp(metadata.revoked_at)}"
                )
            return 0

        target_active = args.command == "enable-tenant"
        result = set_tenant_active(
            args.tenant_name,
            is_active=target_active,
            dry_run=args.dry_run,
            session_factory=session_factory,
        )
        action_word = "enable" if target_active else "disable"
        if result.dry_run:
            print(
                f"[DRY-RUN] tenant={result.tenant_name} "
                f"current_is_active={result.is_active} target_action={action_word}"
            )
        elif result.changed:
            print(
                f"Updated tenant={result.tenant_name} is_active={result.is_active}"
            )
        else:
            print(
                f"Tenant={result.tenant_name} is already is_active={result.is_active}"
            )
        return 0
    except (CollectionValidationError, CollectionNotFoundError, StorageError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
