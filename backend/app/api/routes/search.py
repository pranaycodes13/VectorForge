from fastapi import APIRouter, status

from app.api.dependencies import RateLimitedTenantDep, SearchServiceDep
from app.api.schemas.search import (
    SearchResultResponse,
    VectorSearchRequest,
    VectorSearchResponse,
)

router = APIRouter(
    prefix="/collections/{collection_name}",
    tags=["search"],
    responses={
        status.HTTP_401_UNAUTHORIZED: {
            "description": "Missing, invalid, revoked, or expired API key"
        },
        status.HTTP_403_FORBIDDEN: {"description": "Tenant is disabled"},
        status.HTTP_429_TOO_MANY_REQUESTS: {
            "description": "Rate limit exceeded"
        },
        status.HTTP_503_SERVICE_UNAVAILABLE: {
            "description": "Rate limiting service unavailable"
        },
    },
)


@router.post(
    "/search",
    status_code=status.HTTP_200_OK,
    response_model=VectorSearchResponse,
    responses={
        status.HTTP_404_NOT_FOUND: {"description": "Collection not found"},
        status.HTTP_422_UNPROCESSABLE_CONTENT: {
            "description": (
                "Invalid search request, unsupported metric, "
                "or dimension mismatch"
            )
        },
        status.HTTP_500_INTERNAL_SERVER_ERROR: {
            "description": "Internal storage error"
        },
    },
)
def search_vectors(
    collection_name: str,
    payload: VectorSearchRequest,
    search_service: SearchServiceDep,
    current_tenant: RateLimitedTenantDep,
) -> VectorSearchResponse:
    """Search a persisted collection for the nearest k vectors."""
    results = search_service.search(
        collection_name=collection_name,
        query=payload.query,
        k=payload.k,
        metric=payload.metric,
        tenant_id=current_tenant.tenant_id,
        batch_size=payload.batch_size,
    )
    return VectorSearchResponse(
        collection_name=collection_name,
        metric=payload.metric,
        k=payload.k,
        returned_count=len(results),
        results=[SearchResultResponse.from_domain(item) for item in results],
    )
