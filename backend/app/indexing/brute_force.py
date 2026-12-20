from collections.abc import Iterable, Mapping, Sequence

from app.core.exceptions import (
    DimensionMismatchError,
    DuplicateVectorError,
    VectorNotFoundError,
    VectorValidationError,
)
from app.core.vector import Vector
from app.indexing.results import SearchResult
from app.indexing.validation import (
    resolve_metric,
    validate_k,
    validate_query,
)


class BruteForceIndex:
    """In-memory exact nearest-neighbor vector search index."""

    def __init__(self) -> None:
        self._vectors: dict[str, Vector] = {}
        self._dimension: int | None = None

    def add(self, vector: Vector) -> None:
        """Insert a single vector into the index."""
        self._validate_vector_instance(vector)

        if vector.id in self._vectors:
            raise DuplicateVectorError(
                f"Vector with ID '{vector.id}' already exists"
            )

        if (
            self._dimension is not None
            and vector.dimension != self._dimension
        ):
            raise DimensionMismatchError(
                f"Expected dimension {self._dimension}, "
                f"got {vector.dimension}"
            )

        self._vectors[vector.id] = vector
        self._dimension = vector.dimension

    def add_many(self, vectors: Iterable[Vector]) -> None:
        """Atomically insert multiple vectors into the index."""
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

        if not batch:
            return

        seen_ids: set[str] = set()
        expected_dimension = self._dimension

        for vector in batch:
            self._validate_vector_instance(vector)

            if vector.id in self._vectors or vector.id in seen_ids:
                raise DuplicateVectorError(
                    f"Vector with ID '{vector.id}' already exists"
                )

            if expected_dimension is None:
                expected_dimension = vector.dimension
            elif vector.dimension != expected_dimension:
                raise DimensionMismatchError(
                    f"Expected dimension {expected_dimension}, "
                    f"got {vector.dimension}"
                )

            seen_ids.add(vector.id)

        for vector in batch:
            self._vectors[vector.id] = vector

        self._dimension = expected_dimension

    def remove(self, vector_id: str) -> None:
        """Remove a vector by ID, raising if it does not exist."""
        if not isinstance(vector_id, str) or vector_id not in self._vectors:
            raise VectorNotFoundError(
                f"Vector with ID '{vector_id}' not found"
            )

        del self._vectors[vector_id]
        if not self._vectors:
            self._dimension = None

    def get(self, vector_id: str) -> Vector | None:
        """Retrieve a stored vector by ID, or None if not found."""
        if not isinstance(vector_id, str):
            return None
        return self._vectors.get(vector_id)

    def count(self) -> int:
        """Return the number of vectors currently stored in the index."""
        return len(self._vectors)

    def search(
        self,
        query: Sequence[float] | Vector,
        k: int = 5,
        metric: str = "cosine",
    ) -> list[SearchResult]:
        """Return the nearest k vectors to query using the given metric."""
        validated_k = validate_k(k)
        distance_fn = resolve_metric(metric)
        query_values = validate_query(query, metric=metric)

        if not self._vectors:
            return []

        results = [
            SearchResult(
                vector_id=vector.id,
                distance=distance_fn(query_values, vector.values),
                metadata=vector.metadata,
            )
            for vector in self._vectors.values()
        ]
        results.sort(key=lambda result: (result.distance, result.vector_id))
        return results[:validated_k]

    @staticmethod
    def _validate_vector_instance(vector: object) -> None:
        if not isinstance(vector, Vector):
            raise VectorValidationError(
                "Item must be a Vector instance"
            )
