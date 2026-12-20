import uuid

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.exceptions import CollectionNotFoundError, StorageError
from app.database.models import CollectionRecord
from app.storage.repository import VectorRepository


class CollectionService:
    """Orchestrates collection lifecycle operations over a request session."""

    def __init__(self, session: Session, *, tenant_id: uuid.UUID) -> None:
        self._session = session
        self._repository = VectorRepository(
            session,
            tenant_id=tenant_id,
            autocommit=False,
        )

    def create_collection(
        self,
        name: str,
        dimension: int,
    ) -> CollectionRecord:
        """Create and commit a new collection within the request session."""
        try:
            record = self._repository.create_collection(name, dimension)
            self._session.commit()
            return record
        except SQLAlchemyError as exc:
            self._session.rollback()
            raise StorageError("Failed to create collection") from exc
        except Exception:
            self._session.rollback()
            raise

    def list_collections(self) -> list[CollectionRecord]:
        """Return all collections in deterministic name order."""
        return self._repository.list_collections()

    def get_collection(self, name: str) -> CollectionRecord:
        """Retrieve a collection by name or raise CollectionNotFoundError."""
        record = self._repository.get_collection(name)
        if record is None:
            raise CollectionNotFoundError(f"Collection '{name}' not found")
        return record

    def delete_collection(self, name: str) -> None:
        """Delete a collection and cascade-delete its vectors transactionally."""
        try:
            self._repository.delete_collection(name)
            self._session.commit()
        except SQLAlchemyError as exc:
            self._session.rollback()
            raise StorageError(f"Failed to delete collection '{name}'") from exc
        except Exception:
            self._session.rollback()
            raise
