"""migrate_vectors_to_pgvector

Revision ID: 7f3c2a9b41e0
Revises: 04e499ce2ac0
Create Date: 2026-12-18 20:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op
from app.core.numeric_contract import (
    VECTOR_MAX_DIM,
    quantize_float32_values,
    validate_collection_dimension,
)

revision: str = "7f3c2a9b41e0"
down_revision: str | Sequence[str] | None = "04e499ce2ac0"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _validate_existing_rows(connection: sa.Connection) -> None:
    """Validate all existing collections and vectors before altering storage."""
    collections = connection.execute(
        sa.text(
            "SELECT id, name, dimension FROM collections ORDER BY id ASC"
        )
    ).fetchall()
    for row in collections:
        try:
            validate_collection_dimension(int(row.dimension))
        except Exception as exc:
            raise RuntimeError(
                f"Cannot migrate collection '{row.name}' ({row.id}): "
                f"dimension {row.dimension} violates 1..{VECTOR_MAX_DIM} contract"
            ) from exc

    stmt = sa.text(
        "SELECT v.id, c.name AS collection_name, v.vector_id, "
        "c.dimension, v.values "
        "FROM vectors v "
        "JOIN collections c ON c.id = v.collection_id "
        "ORDER BY v.id ASC"
    ).execution_options(yield_per=500)

    result = connection.execute(stmt)
    for row in result:
        try:
            quantize_float32_values(
                row.values,
                expected_dimension=int(row.dimension),
            )
        except Exception as exc:
            raise RuntimeError(
                "Aborting pgvector migration: legacy vector "
                f"(collection='{row.collection_name}', "
                f"vector_id='{row.vector_id}', row_id={row.id}) "
                f"violates approved float32 numeric contract: {exc}"
            ) from exc


def upgrade() -> None:
    """Validate legacy data, install pgvector, and convert vectors to vector + COLLATE C."""
    connection = op.get_bind()
    _validate_existing_rows(connection)

    op.execute("CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public")

    op.drop_constraint(
        op.f("ck_vectors_vectors_values_non_empty"),
        "vectors",
        type_="check",
    )

    op.execute(
        "ALTER TABLE vectors "
        "ALTER COLUMN values TYPE vector USING (values::real[]::vector)"
    )
    op.execute(
        'ALTER TABLE vectors ALTER COLUMN vector_id TYPE text COLLATE "C"'
    )

    op.create_check_constraint(
        op.f("ck_vectors_vectors_values_non_empty"),
        "vectors",
        "vector_dims(values) > 0",
    )
    op.create_check_constraint(
        op.f("ck_collections_collections_dimension_max"),
        "collections",
        f"dimension <= {VECTOR_MAX_DIM}",
    )


def downgrade() -> None:
    """Revert pgvector column and COLLATE C back to double precision[] and default collation.

    Note: Because pgvector storage is IEEE-754 float32, downgrading casts
    stored float32 components to float64 without recovering pre-migration
    float64 mantissa precision; exact bit-level recovery requires restoring the
    pre-migration logical pg_dump archive.
    """
    op.drop_constraint(
        op.f("ck_collections_collections_dimension_max"),
        "collections",
        type_="check",
    )
    op.drop_constraint(
        op.f("ck_vectors_vectors_values_non_empty"),
        "vectors",
        type_="check",
    )

    op.execute(
        "ALTER TABLE vectors "
        "ALTER COLUMN values TYPE double precision[] "
        "USING (values::real[]::double precision[])"
    )
    op.execute(
        'ALTER TABLE vectors ALTER COLUMN vector_id TYPE text COLLATE "default"'
    )

    op.create_check_constraint(
        op.f("ck_vectors_vectors_values_non_empty"),
        "vectors",
        "coalesce(array_length(values, 1), 0) > 0",
    )
