"""enforce_mandatory_collection_tenant_ownership

Revision ID: 04e499ce2ac0
Revises: 93118411375d
Create Date: 2026-12-12 05:33:14.214796

Notes on downgrade:
    Downgrading restores global uniqueness on ``collections.name``
    (``uq_collections_name``) and makes ``collections.tenant_id`` nullable.
    If multiple tenants currently own collections with the same name,
    downgrade aborts with an explicit error; cross-tenant duplicate
    collection names must be resolved before downgrading.

"""
import uuid
from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "04e499ce2ac0"
down_revision: str | Sequence[str] | None = "93118411375d"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    conn = op.get_bind()

    # Phase A: Backfill any NULL collection ownership without touching
    # already-owned rows or creating a 'default' tenant unnecessarily.
    null_count = conn.execute(
        sa.text("SELECT COUNT(*) FROM collections WHERE tenant_id IS NULL")
    ).scalar_one()
    if null_count > 0:
        default_tenant_id = conn.execute(
            sa.text("SELECT id FROM tenants WHERE name = :name"),
            {"name": "default"},
        ).scalar_one_or_none()
        if default_tenant_id is None:
            default_tenant_id = uuid.uuid4()
            conn.execute(
                sa.text(
                    "INSERT INTO tenants (id, name, is_active) "
                    "VALUES (:id, :name, :is_active)"
                ),
                {
                    "id": default_tenant_id,
                    "name": "default",
                    "is_active": True,
                },
            )
        conn.execute(
            sa.text(
                "UPDATE collections SET tenant_id = :tenant_id "
                "WHERE tenant_id IS NULL"
            ),
            {"tenant_id": default_tenant_id},
        )

    # Phase B: Enforce mandatory tenant ownership (retaining ON DELETE RESTRICT FK).
    op.alter_column(
        "collections",
        "tenant_id",
        existing_type=postgresql.UUID(as_uuid=True),
        nullable=False,
    )

    # Phase C: Switch from global uniqueness to tenant-scoped uniqueness.
    # The (tenant_id, name) composite index leads on tenant_id, making the
    # standalone ix_collections_tenant_id index redundant.
    op.create_unique_constraint(
        "uq_collections_tenant_id_name",
        "collections",
        ["tenant_id", "name"],
    )
    op.drop_constraint("uq_collections_name", "collections", type_="unique")
    op.drop_index("ix_collections_tenant_id", table_name="collections")


def downgrade() -> None:
    conn = op.get_bind()

    collisions = conn.execute(
        sa.text(
            "SELECT name, COUNT(*) AS cnt "
            "FROM collections "
            "GROUP BY name "
            "HAVING COUNT(*) > 1 "
            "ORDER BY name ASC"
        )
    ).all()
    if collisions:
        details = ", ".join(
            f"{row[0]!r} ({row[1]} tenants)" for row in collisions
        )
        raise RuntimeError(
            "Cannot downgrade to global collection-name uniqueness while "
            f"multiple tenants share collection names: {details}. "
            "Resolve or rename duplicate collection names across tenants first."
        )

    op.create_index(
        "ix_collections_tenant_id",
        "collections",
        ["tenant_id"],
        unique=False,
    )
    op.create_unique_constraint(
        "uq_collections_name",
        "collections",
        ["name"],
    )
    op.drop_constraint(
        "uq_collections_tenant_id_name",
        "collections",
        type_="unique",
    )
    op.alter_column(
        "collections",
        "tenant_id",
        existing_type=postgresql.UUID(as_uuid=True),
        nullable=True,
    )
