from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field, StrictInt

from app.core.numeric_contract import VECTOR_MAX_DIM
from app.indexing.results import SearchResult

MAX_SEARCH_K = 1000
MAX_SEARCH_BATCH_SIZE = 5000

SearchMetric = Literal["cosine", "euclidean", "manhattan"]

_StrictFiniteNumber = (
    StrictInt | Annotated[float, Field(strict=True, allow_inf_nan=False)]
)


class VectorSearchRequest(BaseModel):
    """Request payload for persistent exact nearest-neighbor search."""

    query: Annotated[
        list[_StrictFiniteNumber],
        Field(min_length=1, max_length=VECTOR_MAX_DIM),
    ]
    k: Annotated[int, Field(strict=True, gt=0, le=MAX_SEARCH_K)] = 5
    metric: SearchMetric = "cosine"
    batch_size: Annotated[
        int, Field(strict=True, gt=0, le=MAX_SEARCH_BATCH_SIZE)
    ] = 1000


class SearchResultResponse(BaseModel):
    """Serialized nearest-neighbor search match."""

    vector_id: str
    distance: float
    metadata: dict[str, Any]

    @classmethod
    def from_domain(cls, result: SearchResult) -> "SearchResultResponse":
        """Build a response item from a domain SearchResult."""
        return cls(
            vector_id=result.vector_id,
            distance=result.distance,
            metadata=dict(result.metadata),
        )


class VectorSearchResponse(BaseModel):
    """Response payload for persistent vector search."""

    collection_name: str
    metric: SearchMetric
    k: int
    returned_count: int
    results: list[SearchResultResponse]
