import uuid
from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from types import MappingProxyType

import numpy as np
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.exceptions import (
    CollectionNotFoundError,
    CollectionValidationError,
    DimensionMismatchError,
    DuplicateCollectionError,
    DuplicateVectorError,
    StorageError,
    VectorNotFoundError,
    VectorValidationError,
)
from app.core.numeric_contract import (
    float32_array_to_list,
    float32_array_to_tuple,
    quantize_float32_values,
    validate_collection_dimension,
    validate_finite_search_distance,
)
from app.core.vector import Vector
from app.database.models import CollectionRecord, VectorRecord
from app.indexing.results import SearchResult
from app.indexing.validation import validate_k, validate_metric_name


class VectorRepository:
    """PostgreSQL-backed repository for collections and vectors."""

    def __init__(
        self,
        session: Session,
        *,
        tenant_id: uuid.UUID,
        autocommit: bool = True,
    ) -> None:
        if not isinstance(tenant_id, uuid.UUID):
            raise CollectionValidationError("tenant_id must be a valid UUID")
        self._session = session
        self._tenant_id = tenant_id
        self._autocommit = autocommit

    @property
    def tenant_id(self) -> uuid.UUID:
        """Return the mandatory tenant scope for this repository."""
        return self._tenant_id

    def create_collection(
        self,
        name: str,
        dimension: int,
    ) -> CollectionRecord:
        """Create and persist a new vector collection."""
        validated_name = self._validate_collection_name(name)
        validated_dimension = validate_collection_dimension(dimension)

        existing = self._find_collection(validated_name)
        if existing is not None:
            raise DuplicateCollectionError(
                f"Collection '{validated_name}' already exists"
            )

        record = CollectionRecord(
            tenant_id=self._tenant_id,
            name=validated_name,
            dimension=validated_dimension,
        )
        try:
            self._session.add(record)
            self._flush_or_commit()
            return record
        except IntegrityError as exc:
            self._rollback()
            raise DuplicateCollectionError(
                f"Collection '{validated_name}' already exists"
            ) from exc
        except SQLAlchemyError as exc:
            self._rollback()
            raise StorageError("Failed to create collection") from exc

    def get_collection(self, name: str) -> CollectionRecord | None:
        """Fetch a collection record by name, or None if not found."""
        validated_name = self._validate_collection_name(name)
        return self._find_collection(validated_name)

    def list_collections(self) -> list[CollectionRecord]:
        """List all persisted collections for this tenant, ordered by name."""
        with self._translate_read_errors("Failed to list collections"):
            return list(
                self._session.execute(
                    select(CollectionRecord)
                    .where(CollectionRecord.tenant_id == self._tenant_id)
                    .order_by(CollectionRecord.name.asc())
                )
                .scalars()
                .all()
            )

    def delete_collection(self, name: str) -> None:
        """Delete a collection and cascade-delete its stored vectors."""
        collection = self._require_collection(name)
        try:
            self._session.delete(collection)
            self._flush_or_commit()
        except SQLAlchemyError as exc:
            self._rollback()
            raise StorageError(
                f"Failed to delete collection '{collection.name}'"
            ) from exc

    def add_vector(self, collection_name: str, vector: Vector) -> Vector:
        """Persist a single vector into the specified collection."""
        if not isinstance(vector, Vector):
            raise VectorValidationError("Item must be a Vector instance")

        collection = self._require_collection(collection_name)

        quantized = quantize_float32_values(
            vector.values,
            expected_dimension=collection.dimension,
        )
        persisted = Vector(
            id=vector.id,
            values=float32_array_to_tuple(quantized),
            metadata=vector.metadata,
        )

        try:
            existing_id = self._session.execute(
                select(VectorRecord.id).where(
                    VectorRecord.collection_id == collection.id,
                    VectorRecord.vector_id == persisted.id,
                )
            ).scalar_one_or_none()
        except SQLAlchemyError as exc:
            self._rollback()
            raise StorageError("Failed to add vector") from exc

        if existing_id is not None:
            raise DuplicateVectorError(
                f"Vector '{persisted.id}' already exists in "
                f"collection '{collection.name}'"
            )

        record = self._to_record(collection.id, persisted)
        try:
            self._session.add(record)
            self._flush_or_commit()
            return persisted
        except IntegrityError as exc:
            self._rollback()
            raise DuplicateVectorError(
                f"Vector '{persisted.id}' already exists in "
                f"collection '{collection.name}'"
            ) from exc
        except SQLAlchemyError as exc:
            self._rollback()
            raise StorageError("Failed to add vector") from exc

    def add_vectors(
        self,
        collection_name: str,
        vectors: Iterable[Vector],
    ) -> list[Vector]:
        """Atomically persist multiple vectors into the specified collection."""
        if isinstance(vectors, (str, bytes, Mapping)):
            raise VectorValidationError(
                "Vectors must be an iterable of Vector instances"
            )

        try:
            batch = tuple(vectors)
        except TypeError as exc:
            raise VectorValidationError(
                "Vectors must be an iterable of Vector instances"
            ) from exc

        collection = self._require_collection(collection_name)

        if not batch:
            return []

        seen_ids: set[str] = set()
        persisted_batch: list[Vector] = []
        for vector in batch:
            if not isinstance(vector, Vector):
                raise VectorValidationError("Item must be a Vector instance")

            if vector.id in seen_ids:
                raise DuplicateVectorError(
                    f"Duplicate vector ID '{vector.id}' in batch"
                )

            quantized = quantize_float32_values(
                vector.values,
                expected_dimension=collection.dimension,
            )
            persisted_batch.append(
                Vector(
                    id=vector.id,
                    values=float32_array_to_tuple(quantized),
                    metadata=vector.metadata,
                )
            )
            seen_ids.add(vector.id)

        try:
            existing_id = self._session.execute(
                select(VectorRecord.vector_id).where(
                    VectorRecord.collection_id == collection.id,
                    VectorRecord.vector_id.in_(seen_ids),
                )
            ).scalars().first()
        except SQLAlchemyError as exc:
            self._rollback()
            raise StorageError("Failed to add vectors") from exc

        if existing_id is not None:
            raise DuplicateVectorError(
                f"Vector '{existing_id}' already exists in "
                f"collection '{collection.name}'"
            )

        records = [
            self._to_record(collection.id, vector) for vector in persisted_batch
        ]
        try:
            if self._autocommit:
                self._session.add_all(records)
                self._session.flush()
                self._session.commit()
            else:
                with self._session.begin_nested():
                    self._session.add_all(records)
                    self._session.flush()
            return persisted_batch
        except IntegrityError as exc:
            self._rollback()
            raise DuplicateVectorError(
                f"Duplicate vector ID in collection '{collection.name}'"
            ) from exc
        except SQLAlchemyError as exc:
            self._rollback()
            raise StorageError("Failed to add vectors") from exc

    def get_vector(
        self,
        collection_name: str,
        vector_id: str,
    ) -> Vector | None:
        """Retrieve a vector by ID from a collection, or None if missing."""
        validated_id = self._validate_vector_id(vector_id)
        collection = self._require_collection(collection_name)

        with self._translate_read_errors(
            f"Failed to retrieve vector '{validated_id}'"
        ):
            record = self._session.execute(
                select(VectorRecord).where(
                    VectorRecord.collection_id == collection.id,
                    VectorRecord.vector_id == validated_id,
                )
            ).scalar_one_or_none()

        if record is None:
            return None

        return self._to_vector(record)

    def delete_vector(self, collection_name: str, vector_id: str) -> None:
        """Delete a vector by ID from a collection."""
        validated_id = self._validate_vector_id(vector_id)
        collection = self._require_collection(collection_name)

        try:
            record = self._session.execute(
                select(VectorRecord).where(
                    VectorRecord.collection_id == collection.id,
                    VectorRecord.vector_id == validated_id,
                )
            ).scalar_one_or_none()
        except SQLAlchemyError as exc:
            self._rollback()
            raise StorageError(
                f"Failed to delete vector '{validated_id}'"
            ) from exc

        if record is None:
            raise VectorNotFoundError(
                f"Vector '{validated_id}' not found in "
                f"collection '{collection.name}'"
            )

        try:
            self._session.delete(record)
            self._flush_or_commit()
        except SQLAlchemyError as exc:
            self._rollback()
            raise StorageError(
                f"Failed to delete vector '{validated_id}'"
            ) from exc

    def list_vectors(self, collection_name: str) -> list[Vector]:
        """List all vectors stored in a collection as immutable Vectors."""
        collection = self._require_collection(collection_name)

        with self._translate_read_errors(
            f"Failed to list vectors in collection '{collection.name}'"
        ):
            records = (
                self._session.execute(
                    select(VectorRecord)
                    .where(VectorRecord.collection_id == collection.id)
                    .order_by(
                        VectorRecord.created_at.asc(),
                        VectorRecord.vector_id.asc(),
                    )
                )
                .scalars()
                .all()
            )
        return [self._to_vector(record) for record in records]

    def count_vectors(self, collection_name: str) -> int:
        """Return the number of vectors in the specified collection."""
        collection = self._require_collection(collection_name)

        with self._translate_read_errors(
            f"Failed to count vectors in collection '{collection.name}'"
        ):
            count = self._session.execute(
                select(func.count())
                .select_from(VectorRecord)
                .where(VectorRecord.collection_id == collection.id)
            ).scalar_one()
        return int(count)

    def iter_vector_values(
        self,
        collection_name: str,
        *,
        batch_size: int = 1000,
    ) -> Iterator[tuple[str, tuple[float, ...]]]:
        """Stream (vector_id, values) pairs using keyset pagination."""
        if (
            isinstance(batch_size, bool)
            or not isinstance(batch_size, int)
            or batch_size <= 0
        ):
            raise VectorValidationError(
                "batch_size must be a positive integer"
            )

        collection = self._require_collection(collection_name)
        collection_id = collection.id
        resolved_name = collection.name

        def _iterate() -> Iterator[tuple[str, tuple[float, ...]]]:
            last_vector_id: str | None = None
            while True:
                stmt = (
                    select(VectorRecord.vector_id, VectorRecord.values)
                    .where(VectorRecord.collection_id == collection_id)
                    .order_by(VectorRecord.vector_id.asc())
                    .limit(batch_size)
                )
                if last_vector_id is not None:
                    stmt = stmt.where(VectorRecord.vector_id > last_vector_id)

                with self._translate_read_errors(
                    f"Failed to stream vectors for collection '{resolved_name}'"
                ):
                    rows = self._session.execute(stmt).all()
                if not rows:
                    break

                for vector_id, raw_values in rows:
                    yield (
                        vector_id,
                        tuple(float(value) for value in raw_values),
                    )

                last_vector_id = rows[-1][0]
                if len(rows) < batch_size:
                    break

        return _iterate()

    def iter_vector_batches(
        self,
        collection_name: str,
        *,
        batch_size: int = 1000,
    ) -> Iterator[tuple[list[str], np.ndarray]]:
        """Stream bounded (vector_ids, float64_matrix) batches using keyset pagination."""
        if (
            isinstance(batch_size, bool)
            or not isinstance(batch_size, int)
            or batch_size <= 0
        ):
            raise VectorValidationError(
                "batch_size must be a positive integer"
            )

        collection = self._require_collection(collection_name)
        collection_id = collection.id
        collection_dim = collection.dimension
        resolved_name = collection.name

        def _iterate() -> Iterator[tuple[list[str], np.ndarray]]:
            last_vector_id: str | None = None
            while True:
                stmt = (
                    select(VectorRecord.vector_id, VectorRecord.values)
                    .where(VectorRecord.collection_id == collection_id)
                    .order_by(VectorRecord.vector_id.asc())
                    .limit(batch_size)
                )
                if last_vector_id is not None:
                    stmt = stmt.where(VectorRecord.vector_id > last_vector_id)

                with self._translate_read_errors(
                    f"Failed to stream vectors for collection '{resolved_name}'"
                ):
                    rows = self._session.execute(stmt).all()
                if not rows:
                    break

                vector_ids = [row[0] for row in rows]
                raw_batch = [row[1] for row in rows]
                try:
                    matrix = np.asarray(raw_batch, dtype=np.float64)
                except (TypeError, ValueError) as exc:
                    for raw_values in raw_batch:
                        if not isinstance(raw_values, (list, tuple)):
                            raise VectorValidationError(
                                "Malformed vector values"
                            ) from exc
                        if len(raw_values) != collection_dim:
                            raise DimensionMismatchError(
                                f"Expected dimension {collection_dim}, "
                                f"got {len(raw_values)}"
                            ) from exc
                    raise VectorValidationError(
                        "Malformed vector values"
                    ) from exc

                if matrix.ndim != 2 or matrix.shape[1] != collection_dim:
                    for raw_values in raw_batch:
                        if not isinstance(raw_values, (list, tuple)):
                            raise VectorValidationError(
                                "Malformed vector values"
                            )
                        if len(raw_values) != collection_dim:
                            raise DimensionMismatchError(
                                f"Expected dimension {collection_dim}, "
                                f"got {len(raw_values)}"
                            )
                    actual_dim = (
                        int(matrix.shape[1]) if matrix.ndim == 2 else 0
                    )
                    raise DimensionMismatchError(
                        f"Expected dimension {collection_dim}, "
                        f"got {actual_dim}"
                    )

                yield vector_ids, matrix

                last_vector_id = rows[-1][0]
                if len(rows) < batch_size:
                    break

        return _iterate()

    def get_vectors_by_ids(
        self,
        collection_name: str,
        vector_ids: Iterable[str],
    ) -> list[Vector]:
        """Hydrate full Vector objects for the requested IDs in order.

        Duplicate IDs in ``vector_ids`` are deduplicated while preserving
        first-seen order. Missing IDs are omitted.
        """
        if isinstance(vector_ids, (str, bytes, Mapping)):
            raise VectorValidationError(
                "vector_ids must be an iterable of vector IDs"
            )

        try:
            raw_ids = tuple(vector_ids)
        except TypeError as exc:
            raise VectorValidationError(
                "vector_ids must be an iterable of vector IDs"
            ) from exc

        validated_ids = [
            self._validate_vector_id(vector_id) for vector_id in raw_ids
        ]
        collection = self._require_collection(collection_name)

        if not validated_ids:
            return []

        unique_ids = list(dict.fromkeys(validated_ids))
        with self._translate_read_errors(
            f"Failed to hydrate vectors for collection '{collection.name}'"
        ):
            records = (
                self._session.execute(
                    select(VectorRecord).where(
                        VectorRecord.collection_id == collection.id,
                        VectorRecord.vector_id.in_(unique_ids),
                    )
                )
                .scalars()
                .all()
            )
        by_id = {
            record.vector_id: self._to_vector(record) for record in records
        }
        return [
            by_id[vector_id]
            for vector_id in unique_ids
            if vector_id in by_id
        ]

    def search_vectors(
        self,
        collection_name: str,
        query: Sequence[float] | Vector | np.ndarray,
        *,
        k: int = 5,
        metric: str = "cosine",
        collection: CollectionRecord | None = None,
    ) -> list[SearchResult]:
        """Run PostgreSQL pgvector exact Top-K search with winner-only hydration."""
        validated_k = validate_k(k)
        validated_metric = validate_metric_name(metric)

        target_collection = (
            collection
            if collection is not None
            else self._require_collection(collection_name)
        )
        raw_query = query.values if isinstance(query, Vector) else query
        quantized_query = quantize_float32_values(
            raw_query,
            expected_dimension=target_collection.dimension,
            metric=validated_metric,
        )

        if validated_metric == "cosine":
            with self._translate_read_errors(
                "Failed to validate cosine candidates in collection "
                f"'{target_collection.name}'"
            ):
                has_zero = self._session.execute(
                    select(1)
                    .select_from(VectorRecord)
                    .where(
                        VectorRecord.collection_id == target_collection.id,
                        func.vector_norm(VectorRecord.values) == 0,
                    )
                    .limit(1)
                ).scalar_one_or_none()
            if has_zero is not None:
                raise VectorValidationError(
                    "Cosine distance is undefined for zero vectors"
                )

        query_param = float32_array_to_list(quantized_query)
        if validated_metric == "cosine":
            distance_expr = VectorRecord.values.cosine_distance(query_param)
        elif validated_metric == "euclidean":
            distance_expr = VectorRecord.values.l2_distance(query_param)
        else:
            distance_expr = VectorRecord.values.l1_distance(query_param)

        candidates = (
            select(
                VectorRecord.id.label("row_id"),
                VectorRecord.vector_id.label("vector_id"),
                distance_expr.label("distance"),
            )
            .where(VectorRecord.collection_id == target_collection.id)
            .subquery("candidates")
        )
        topk = (
            select(
                candidates.c.row_id,
                candidates.c.vector_id,
                candidates.c.distance,
            )
            .order_by(
                candidates.c.distance.asc(),
                candidates.c.vector_id.collate("C").asc(),
            )
            .limit(validated_k)
            .cte("topk")
        )
        stmt = (
            select(
                topk.c.vector_id,
                topk.c.distance,
                VectorRecord.metadata_json,
            )
            .select_from(topk)
            .join(VectorRecord, VectorRecord.id == topk.c.row_id)
            .order_by(
                topk.c.distance.asc(),
                VectorRecord.vector_id.collate("C").asc(),
            )
        )

        with self._translate_read_errors(
            f"Failed to search vectors in collection '{target_collection.name}'"
        ):
            rows = self._session.execute(stmt).all()

        return [
            SearchResult(
                vector_id=row[0],
                distance=validate_finite_search_distance(row[1]),
                metadata=MappingProxyType(dict(row[2])),
            )
            for row in rows
        ]

    def _find_collection(self, name: str) -> CollectionRecord | None:
        with self._translate_read_errors(
            f"Failed to retrieve collection '{name}'"
        ):
            return self._session.execute(
                select(CollectionRecord).where(
                    CollectionRecord.tenant_id == self._tenant_id,
                    CollectionRecord.name == name,
                )
            ).scalar_one_or_none()

    @contextmanager
    def _translate_read_errors(self, message: str) -> Iterator[None]:
        try:
            yield
        except SQLAlchemyError as exc:
            raise StorageError(message) from exc

    def _require_collection(self, name: str) -> CollectionRecord:
        validated_name = self._validate_collection_name(name)
        collection = self._find_collection(validated_name)
        if collection is None:
            raise CollectionNotFoundError(
                f"Collection '{validated_name}' not found"
            )
        return collection

    def _flush_or_commit(self) -> None:
        self._session.flush()
        if self._autocommit:
            self._session.commit()

    def _rollback(self) -> None:
        if self._autocommit:
            self._session.rollback()

    @staticmethod
    def _validate_collection_name(name: object) -> str:
        if not isinstance(name, str) or not name.strip():
            raise CollectionValidationError(
                "Collection name cannot be empty"
            )
        return name

    @staticmethod
    def _validate_vector_id(vector_id: object) -> str:
        if not isinstance(vector_id, str) or not vector_id.strip():
            raise VectorValidationError("Vector ID cannot be empty")
        return vector_id

    @staticmethod
    def _to_record(collection_id: object, vector: Vector) -> VectorRecord:
        return VectorRecord(
            collection_id=collection_id,
            vector_id=vector.id,
            values=list(vector.values),
            metadata_json=dict(vector.metadata),
        )

    @staticmethod
    def _to_vector(record: VectorRecord) -> Vector:
        return Vector(
            id=record.vector_id,
            values=tuple(record.values),
            metadata=dict(record.metadata_json),
        )
