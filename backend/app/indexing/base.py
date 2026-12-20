from collections.abc import Iterable, Sequence
from typing import Protocol, runtime_checkable

from app.core.vector import Vector
from app.indexing.results import SearchResult


@runtime_checkable
class VectorIndex(Protocol):
    """Storage-independent structural contract for vector search indexes."""

    def add(self, vector: Vector) -> None: ...

    def add_many(self, vectors: Iterable[Vector]) -> None: ...

    def remove(self, vector_id: str) -> None: ...

    def get(self, vector_id: str) -> Vector | None: ...

    def count(self) -> int: ...

    def search(
        self,
        query: Sequence[float] | Vector,
        k: int = 5,
        metric: str = "cosine",
    ) -> list[SearchResult]: ...
