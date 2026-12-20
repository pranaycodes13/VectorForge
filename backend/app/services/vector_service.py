import uuid
from collections.abc import Iterable

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.exceptions import StorageError, VectorNotFoundError
from app.core.vector import Vector
from app.storage.repository import VectorRepository


class VectorService:
    """Orchestrates vector persistence operations over a request session."""

    def __init__(self, session: Session, *, tenant_id: uuid.UUID) -> None:
        self._session = session
        self._repository = VectorRepository(
            session,
            tenant_id=tenant_id,
            autocommit=False,
        )

    def add_vector(self, collection_name: str, vector: Vector) -> Vector:
        """Persist a single vector in the collection and commit."""
        try:
            persisted = self._repository.add_vector(collection_name, vector)
            self._session.commit()
            return persisted
        except SQLAlchemyError as exc:
            self._session.rollback()
            raise StorageError("Failed to add vector") from exc
        except Exception:
            self._session.rollback()
            raise

    def add_vectors(
        self,
        collection_name: str,
        vectors: Iterable[Vector],
    ) -> list[Vector]:
        """Atomically persist multiple vectors in the collection and commit."""
        batch = list(vectors)
        try:
            persisted = self._repository.add_vectors(collection_name, batch)
            self._session.commit()
            return persisted
        except SQLAlchemyError as exc:
            self._session.rollback()
            raise StorageError("Failed to add vectors") from exc
        except Exception:
            self._session.rollback()
            raise

    def get_vector(self, collection_name: str, vector_id: str) -> Vector:
        """Retrieve a vector from the collection or raise VectorNotFoundError."""
        vector = self._repository.get_vector(collection_name, vector_id)
        if vector is None:
            raise VectorNotFoundError(
                f"Vector '{vector_id}' not found in "
                f"collection '{collection_name}'"
            )
        return vector

    def delete_vector(self, collection_name: str, vector_id: str) -> None:
        """Delete a vector from the collection and commit."""
        try:
            self._repository.delete_vector(collection_name, vector_id)
            self._session.commit()
        except SQLAlchemyError as exc:
            self._session.rollback()
            raise StorageError(f"Failed to delete vector '{vector_id}'") from exc
        except Exception:
            self._session.rollback()
            raise
