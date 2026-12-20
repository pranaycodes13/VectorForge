
import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any

from app.core.exceptions import VectorValidationError


@dataclass(frozen=True)
class Vector:
    id: str
    values: tuple[float, ...]
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.id, str) or not self.id.strip():
            raise VectorValidationError("Vector ID cannot be empty")

        try:
            raw_values = tuple(self.values)
        except TypeError as exc:
            raise VectorValidationError(
                "Vector values must be iterable"
            ) from exc

        if not raw_values:
            raise VectorValidationError("Vector cannot be empty")

        if any(
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            for value in raw_values
        ):
            raise VectorValidationError(
                "Vector values must be numeric"
            )

        values = tuple(float(value) for value in raw_values)

        if not all(math.isfinite(value) for value in values):
            raise VectorValidationError(
                "Vector values must be finite"
            )

        if not isinstance(self.metadata, Mapping):
            raise VectorValidationError(
                "Metadata must be a mapping"
            )

        object.__setattr__(self, "values", values)
        object.__setattr__(
            self,
            "metadata",
            MappingProxyType(dict(self.metadata)),
        )

    @property
    def dimension(self) -> int:
        return len(self.values)
