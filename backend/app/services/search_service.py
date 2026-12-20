import heapq
import time
import uuid
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass

import numpy as np
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.core.distance import prepare_cosine_query
from app.core.exceptions import (
    CollectionNotFoundError,
    CollectionValidationError,
    DimensionMismatchError,
    StorageError,
    UnsupportedMetricError,
    VectorValidationError,
)
from app.core.metrics import SEARCH_METRICS, HttpMetrics, get_default_metrics
from app.core.numeric_contract import quantize_float32_values
from app.core.vector import Vector
from app.database.session import get_default_session_factory
from app.indexing.results import SearchResult
from app.indexing.validation import (
    resolve_batch_metric,
    validate_k,
    validate_metric_name,
)
from app.storage.repository import VectorRepository


@dataclass(frozen=True, slots=True)
class _HeapCandidate:
    """Max-heap wrapper keeping the worst (largest) candidate at root."""

    distance: float
    vector_id: str

    def __lt__(self, other: "_HeapCandidate") -> bool:
        if self.distance != other.distance:
            return self.distance > other.distance
        return self.vector_id > other.vector_id


def _select_batch_topk_indices(
    distances: np.ndarray,
    batch_ids: Sequence[str],
    k: int,
) -> Sequence[int]:
    """Select indices of the batch-local top-k candidates under (distance, id)."""
    n = len(batch_ids)
    if n <= k:
        return range(n)

    cutoff = float(np.partition(distances, k - 1)[k - 1])
    strict_idx = np.flatnonzero(distances < cutoff)
    tie_idx = np.flatnonzero(distances == cutoff)

    needed_ties = k - len(strict_idx)
    if len(tie_idx) <= needed_ties:
        return [int(i) for i in strict_idx] + [int(i) for i in tie_idx]

    sorted_ties = sorted(
        (int(i) for i in tie_idx),
        key=lambda idx: batch_ids[idx],
    )[:needed_ties]
    return [int(i) for i in strict_idx] + sorted_ties


def _merge_batch_topk(
    heap: list[_HeapCandidate],
    k: int,
    batch_ids: Sequence[str],
    distances: np.ndarray,
) -> None:
    """Merge batch-local top-k candidates into the bounded global max-heap."""
    for idx in _select_batch_topk_indices(distances, batch_ids, k):
        dist = float(distances[idx])
        vid = batch_ids[idx]
        if len(heap) < k:
            heapq.heappush(heap, _HeapCandidate(distance=dist, vector_id=vid))
        else:
            worst = heap[0]
            if dist < worst.distance or (
                dist == worst.distance and vid < worst.vector_id
            ):
                heapq.heapreplace(
                    heap,
                    _HeapCandidate(distance=dist, vector_id=vid),
                )


def _iter_value_chunks(
    stream: Iterator[tuple[str, tuple[float, ...]]],
    batch_size: int,
) -> Iterator[tuple[list[str], list[tuple[float, ...]]]]:
    """Chunk an (id, values) iterator into bounded batches for fallback repos."""
    chunk_ids: list[str] = []
    chunk_vals: list[tuple[float, ...]] = []
    for vector_id, values in stream:
        chunk_ids.append(vector_id)
        chunk_vals.append(values)
        if len(chunk_ids) >= batch_size:
            yield chunk_ids, chunk_vals
            chunk_ids = []
            chunk_vals = []
    if chunk_ids:
        yield chunk_ids, chunk_vals


class VectorSearchService:
    """Persistent exact nearest-neighbor search service over PostgreSQL."""

    def __init__(
        self,
        session_factory: sessionmaker[Session] | Callable[[], Session] | None = None,
        *,
        repository_factory: (
            Callable[[Session, uuid.UUID], VectorRepository] | None
        ) = None,
        metrics: HttpMetrics | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._repository_factory = repository_factory or (
            lambda session, tenant_id: VectorRepository(
                session,
                tenant_id=tenant_id,
                autocommit=False,
            )
        )
        self._metrics = metrics

    @staticmethod
    def _classify_failure(exc: Exception) -> str:
        if isinstance(
            exc,
            (
                CollectionValidationError,
                VectorValidationError,
                DimensionMismatchError,
                UnsupportedMetricError,
            ),
        ):
            return "validation"
        if isinstance(exc, CollectionNotFoundError):
            return "collection_not_found"
        if isinstance(exc, (StorageError, SQLAlchemyError)):
            return "storage"
        return "internal"

    def search(
        self,
        collection_name: str,
        query: Sequence[float] | Vector,
        k: int = 5,
        metric: str = "cosine",
        *,
        tenant_id: uuid.UUID,
        batch_size: int = 1000,
    ) -> list[SearchResult]:
        """Search a tenant's persisted collection for the nearest k vectors."""
        metrics = self._metrics or get_default_metrics()
        metric_label = (
            metric
            if isinstance(metric, str) and metric in SEARCH_METRICS
            else "invalid"
        )
        start = time.perf_counter()
        outcome = "failure"
        vectors_scanned = 0

        try:
            if not isinstance(tenant_id, uuid.UUID):
                raise CollectionValidationError(
                    "tenant_id must be a valid UUID"
                )

            if (
                not isinstance(collection_name, str)
                or not collection_name.strip()
            ):
                raise CollectionValidationError(
                    "Collection name cannot be empty"
                )

            validated_k = validate_k(k)
            validated_metric = validate_metric_name(metric)
            raw_query = query.values if isinstance(query, Vector) else query
            quantized_query = quantize_float32_values(
                raw_query,
                metric=validated_metric,
            )

            if (
                isinstance(batch_size, bool)
                or not isinstance(batch_size, int)
                or batch_size <= 0
            ):
                raise VectorValidationError(
                    "batch_size must be a positive integer"
                )

            session: Session | None = None
            try:
                factory = (
                    self._session_factory or get_default_session_factory()
                )
                session = factory()
                with session.begin():
                    session.connection(
                        execution_options={
                            "isolation_level": "REPEATABLE READ"
                        }
                    )
                    repo = self._repository_factory(session, tenant_id)

                    collection = repo.get_collection(collection_name)
                    if collection is None:
                        raise CollectionNotFoundError(
                            f"Collection '{collection_name}' not found"
                        )

                    if len(quantized_query) != collection.dimension:
                        raise DimensionMismatchError(
                            f"Expected dimension {collection.dimension}, "
                            f"got {len(quantized_query)}"
                        )

                    if hasattr(repo, "search_vectors"):
                        results = repo.search_vectors(
                            collection_name,
                            quantized_query,
                            k=validated_k,
                            metric=validated_metric,
                            collection=collection,
                        )
                        if results:
                            vectors_scanned = repo.count_vectors(
                                collection_name
                            )
                        outcome = "success"
                        return results

                    batch_distance_fn = resolve_batch_metric(validated_metric)
                    query_values = tuple(quantized_query.tolist())
                    prepared_query = (
                        prepare_cosine_query(query_values)
                        if validated_metric == "cosine"
                        else np.asarray(quantized_query, dtype=np.float64)
                    )
                    use_batch_api = hasattr(repo, "iter_vector_batches") and (
                        not isinstance(repo, VectorRepository)
                        or type(repo).iter_vector_values
                        is VectorRepository.iter_vector_values
                    )
                    batch_iter = (
                        repo.iter_vector_batches(
                            collection_name,
                            batch_size=batch_size,
                        )
                        if use_batch_api
                        else _iter_value_chunks(
                            repo.iter_vector_values(
                                collection_name,
                                batch_size=batch_size,
                            ),
                            batch_size,
                        )
                    )

                    heap: list[_HeapCandidate] = []
                    for batch_ids, batch_vectors in batch_iter:
                        distances = batch_distance_fn(
                            query_values,
                            batch_vectors,
                            prepared_query=prepared_query,
                        )
                        vectors_scanned += len(batch_ids)
                        _merge_batch_topk(
                            heap,
                            validated_k,
                            batch_ids,
                            distances,
                        )

                    if not heap:
                        outcome = "success"
                        return []

                    ranked = sorted(
                        heap,
                        key=lambda item: (item.distance, item.vector_id),
                    )
                    winning_ids = [item.vector_id for item in ranked]
                    hydrated = repo.get_vectors_by_ids(
                        collection_name,
                        winning_ids,
                    )
                    by_id = {vector.id: vector for vector in hydrated}

                    results = [
                        SearchResult(
                            vector_id=item.vector_id,
                            distance=item.distance,
                            metadata=by_id[item.vector_id].metadata,
                        )
                        for item in ranked
                        if item.vector_id in by_id
                    ]
                    outcome = "success"
                    return results
            except SQLAlchemyError as exc:
                raise StorageError(
                    "Failed to execute vector search"
                ) from exc
            finally:
                if session is not None:
                    session.close()
        except Exception as exc:
            metrics.search_failures_total.labels(
                reason=self._classify_failure(exc)
            ).inc()
            raise
        finally:
            duration = max(0.0, time.perf_counter() - start)
            metrics.search_duration_seconds.labels(
                metric=metric_label,
                outcome=outcome,
            ).observe(duration)
            if vectors_scanned > 0 and metric_label in SEARCH_METRICS:
                metrics.search_vectors_scanned_total.labels(
                    metric=metric_label
                ).inc(vectors_scanned)
