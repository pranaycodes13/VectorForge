import uuid
from datetime import datetime
from typing import Any

import numpy as np
from pgvector import Vector as PgVectorValue
from pgvector.sqlalchemy import Vector as PgVector
from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import (
    JSONB,
    UUID,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base


class CanonicalFloat32Vector(PgVector):
    """pgvector TypeEngine returning canonical IEEE-754 float32 Python floats."""

    cache_ok = True

    def result_processor(self, dialect: Any, coltype: Any) -> Any:
        def process(value: Any) -> list[float] | None:
            if value is None:
                return None
            if isinstance(value, PgVectorValue):
                return value.to_numpy().tolist()
            if isinstance(value, str):
                inner = value.strip()
                if inner.startswith("[") and inner.endswith("]"):
                    inner = inner[1:-1]
                if not inner:
                    return []
                return np.fromstring(inner, sep=",", dtype=np.float32).tolist()
            return np.asarray(value, dtype=np.float32).tolist()

        return process


class TenantRecord(Base):
    """ORM model representing an isolated workspace/tenant."""

    __tablename__ = "tenants"
    __table_args__ = (
        CheckConstraint(
            "length(btrim(name)) > 0",
            name="tenants_name_non_empty",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )
    name: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        unique=True,
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default=text("true"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    collections: Mapped[list["CollectionRecord"]] = relationship(
        back_populates="tenant",
        passive_deletes=True,
    )
    api_keys: Mapped[list["ApiKeyRecord"]] = relationship(
        back_populates="tenant",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )


class ApiKeyRecord(Base):
    """ORM model representing a hashed tenant-scoped API key."""

    __tablename__ = "api_keys"
    __table_args__ = (
        CheckConstraint(
            "length(btrim(public_id)) > 0",
            name="api_keys_public_id_non_empty",
        ),
        CheckConstraint(
            "length(btrim(name)) > 0",
            name="api_keys_name_non_empty",
        ),
        CheckConstraint(
            "key_hash ~ '^[0-9a-f]{64}$'",
            name="api_keys_key_hash_sha256_hex",
        ),
        Index("ix_api_keys_tenant_id", "tenant_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
    )
    public_id: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        unique=True,
    )
    key_hash: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
    )
    name: Mapped[str] = mapped_column(
        Text,
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    revoked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    tenant: Mapped[TenantRecord] = relationship(
        back_populates="api_keys",
    )


class CollectionRecord(Base):
    """ORM model representing a persisted vector collection."""

    __tablename__ = "collections"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "name",
            name="uq_collections_tenant_id_name",
        ),
        CheckConstraint(
            "length(btrim(name)) > 0",
            name="collections_name_non_empty",
        ),
        CheckConstraint(
            "dimension > 0",
            name="collections_dimension_positive",
        ),
        CheckConstraint(
            "dimension <= 16000",
            name="collections_dimension_max",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("tenants.id", ondelete="RESTRICT"),
        nullable=False,
    )
    name: Mapped[str] = mapped_column(
        Text,
        nullable=False,
    )
    dimension: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    tenant: Mapped[TenantRecord] = relationship(
        back_populates="collections",
    )
    vectors: Mapped[list["VectorRecord"]] = relationship(
        back_populates="collection",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )


class VectorRecord(Base):
    """ORM model representing a persisted vector inside a collection."""

    __tablename__ = "vectors"
    __table_args__ = (
        UniqueConstraint(
            "collection_id",
            "vector_id",
            name="uq_vectors_collection_id_vector_id",
        ),
        CheckConstraint(
            "length(btrim(vector_id)) > 0",
            name="vectors_vector_id_non_empty",
        ),
        CheckConstraint(
            "vector_dims(values) > 0",
            name="vectors_values_non_empty",
        ),
        Index("ix_vectors_collection_id", "collection_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )
    collection_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("collections.id", ondelete="CASCADE"),
        nullable=False,
    )
    vector_id: Mapped[str] = mapped_column(
        Text(collation="C"),
        nullable=False,
    )
    values: Mapped[list[float]] = mapped_column(
        CanonicalFloat32Vector(),
        nullable=False,
    )
    metadata_json: Mapped[dict[str, Any]] = mapped_column(
        "metadata",
        JSONB,
        nullable=False,
        server_default=text("'{}'::jsonb"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    collection: Mapped[CollectionRecord] = relationship(
        back_populates="vectors",
    )
