import uuid
from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.core.numeric_contract import VECTOR_MAX_DIM


class CollectionCreateRequest(BaseModel):
    """Request payload for creating a new vector collection."""

    name: str
    dimension: Annotated[int, Field(strict=True, gt=0, le=VECTOR_MAX_DIM)]

    @field_validator("name")
    @classmethod
    def _validate_non_empty_name(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Collection name cannot be empty")
        return value


class CollectionResponse(BaseModel):
    """Serialized representation of a persisted vector collection."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    dimension: int
    created_at: datetime


class CollectionListResponse(BaseModel):
    """Response payload listing persisted collections."""

    items: list[CollectionResponse]
