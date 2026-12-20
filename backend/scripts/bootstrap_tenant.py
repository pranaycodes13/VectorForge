import argparse
import sys
from collections.abc import Callable, Sequence

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.core.exceptions import (
    CollectionNotFoundError,
    CollectionValidationError,
    DuplicateCollectionError,
    StorageError,
)
from app.database.models import ApiKeyRecord, TenantRecord
from app.database.session import get_default_session_factory
from app.security.api_keys import IssuedApiKey, generate_api_key


def _validate_names(tenant_name: object, key_name: object) -> tuple[str, str]:
    if not isinstance(tenant_name, str) or not tenant_name.strip():
        raise CollectionValidationError("Tenant name cannot be empty")
    if not isinstance(key_name, str) or not key_name.strip():
        raise CollectionValidationError("API key name cannot be empty")
    return tenant_name, key_name


def bootstrap_tenant(
    tenant_name: str,
    key_name: str,
    *,
    session_factory: sessionmaker[Session] | Callable[[], Session] | None = None,
) -> tuple[TenantRecord, IssuedApiKey]:
    """Create a tenant and initial API key inside a single transaction."""
    validated_tenant, validated_key = _validate_names(tenant_name, key_name)

    factory = session_factory or get_default_session_factory()
    session = factory()
    try:
        existing = session.execute(
            select(TenantRecord.id).where(
                TenantRecord.name == validated_tenant
            )
        ).scalar_one_or_none()
        if existing is not None:
            raise DuplicateCollectionError(
                f"Tenant '{validated_tenant}' already exists"
            )

        issued = generate_api_key()
        tenant = TenantRecord(name=validated_tenant)
        session.add(tenant)
        session.flush()

        api_key = ApiKeyRecord(
            tenant_id=tenant.id,
            public_id=issued.public_id,
            key_hash=issued.key_hash,
            name=validated_key,
        )
        session.add(api_key)
        session.commit()
        return tenant, issued
    except IntegrityError as exc:
        session.rollback()
        raise DuplicateCollectionError(
            f"Tenant '{validated_tenant}' already exists"
        ) from exc
    except SQLAlchemyError as exc:
        session.rollback()
        raise StorageError("Failed to bootstrap tenant") from exc
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def issue_api_key_for_tenant(
    tenant_name: str,
    key_name: str,
    *,
    session_factory: sessionmaker[Session] | Callable[[], Session] | None = None,
) -> tuple[TenantRecord, IssuedApiKey]:
    """Issue an additional API key for an existing tenant."""
    validated_tenant, validated_key = _validate_names(tenant_name, key_name)

    factory = session_factory or get_default_session_factory()
    session = factory()
    try:
        tenant = session.execute(
            select(TenantRecord).where(TenantRecord.name == validated_tenant)
        ).scalar_one_or_none()
        if tenant is None:
            raise CollectionNotFoundError(
                f"Tenant '{validated_tenant}' not found"
            )

        issued = generate_api_key()
        api_key = ApiKeyRecord(
            tenant_id=tenant.id,
            public_id=issued.public_id,
            key_hash=issued.key_hash,
            name=validated_key,
        )
        session.add(api_key)
        session.commit()
        return tenant, issued
    except SQLAlchemyError as exc:
        session.rollback()
        raise StorageError("Failed to issue API key") from exc
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Bootstrap a VectorForge tenant or issue an API key.",
    )
    target_group = parser.add_mutually_exclusive_group(required=True)
    target_group.add_argument(
        "--tenant-name",
        help="Unique non-empty name for a new tenant workspace.",
    )
    target_group.add_argument(
        "--existing-tenant-name",
        help="Existing tenant name to issue an additional API key for.",
    )
    parser.add_argument(
        "--key-name",
        required=True,
        help="Descriptive name for the API key.",
    )
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    session_factory: sessionmaker[Session] | Callable[[], Session] | None = None,
) -> int:
    """CLI entrypoint for bootstrapping a tenant and printing its API key once."""
    args = _build_parser().parse_args(list(argv) if argv is not None else None)
    try:
        if args.existing_tenant_name is not None:
            tenant, issued = issue_api_key_for_tenant(
                args.existing_tenant_name,
                args.key_name,
                session_factory=session_factory,
            )
            action_line = (
                f"API key issued for tenant: {tenant.name} (id={tenant.id})"
            )
        else:
            tenant, issued = bootstrap_tenant(
                args.tenant_name,
                args.key_name,
                session_factory=session_factory,
            )
            action_line = f"Tenant created: {tenant.name} (id={tenant.id})"
    except (
        CollectionNotFoundError,
        CollectionValidationError,
        DuplicateCollectionError,
        StorageError,
    ) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    print(action_line)
    print(f"API key ID: {issued.public_id}")
    print(f"API key: {issued.full_key}")
    print(
        "WARNING: Store this API key securely now. "
        "It cannot be retrieved again."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
