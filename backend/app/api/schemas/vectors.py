from typing import Annotated, Any

from pydantic import BaseModel, Field, StrictInt, field_validator

from app.core.numeric_contract import (
    VECTOR_MAX_DIM,
    float32_array_to_tuple,
    quantize_float32_values,
)
from app.core.vector import Vector

MAX_VECTOR_BATCH_SIZE = 1000

_StrictFiniteNumber = (
    StrictInt | Annotated[float, Field(strict=True, allow_inf_nan=False)]
)


class VectorCreateRequest(BaseModel):
    """Request payload for inserting a single vector."""

    vector_id: str
    values: Annotated[
        list[_StrictFiniteNumber],
        Field(min_length=1, max_length=VECTOR_MAX_DIM),
    ]
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("vector_id")
    @classmethod
    def _validate_vector_id(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Vector ID cannot be empty")
        return value

    def to_domain(self) -> Vector:
        """Convert the request payload into an immutable float32 domain Vector."""
        quantized = quantize_float32_values(self.values)
        return Vector(
            id=self.vector_id,
            values=float32_array_to_tuple(quantized),
            metadata=self.metadata,
        )


class VectorBatchCreateRequest(BaseModel):
    """Request payload for atomic bulk vector insertion."""

    vectors: Annotated[
        list[VectorCreateRequest],
        Field(min_length=1, max_length=MAX_VECTOR_BATCH_SIZE),
    ]


class VectorResponse(BaseModel):
    """Serialized representation of a persisted vector."""

    vector_id: str
    values: list[float]
    metadata: dict[str, Any]

    @classmethod
    def from_domain(cls, vector: Vector) -> "VectorResponse":
        """Build a response model from an immutable domain Vector."""
        return cls(
            vector_id=vector.id,
            values=list(vector.values),
            metadata=dict(vector.metadata),
        )


class VectorBatchCreateResponse(BaseModel):
    """Response payload summarizing an atomic bulk vector insertion."""

    inserted_count: int
    vectors: list[VectorResponse]
