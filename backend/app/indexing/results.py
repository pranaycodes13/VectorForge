from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class SearchResult:
    """Represents a single nearest-neighbor search match."""

    vector_id: str
    distance: float
    metadata: Mapping[str, Any] = field(default_factory=dict)
