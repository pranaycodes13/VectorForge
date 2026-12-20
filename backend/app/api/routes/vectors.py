from fastapi import APIRouter, Response, status

from app.api.dependencies import DbSession, RateLimitedTenantDep
from app.api.schemas.vectors import (
    VectorBatchCreateRequest,
    VectorBatchCreateResponse,
    VectorCreateRequest,
    VectorResponse,
)
from app.services.vector_service import VectorService

router = APIRouter(
    prefix="/collections/{collection_name}/vectors",
    tags=["vectors"],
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
    "",
    status_code=status.HTTP_201_CREATED,
    response_model=VectorResponse,
    responses={
        status.HTTP_404_NOT_FOUND: {"description": "Collection not found"},
        status.HTTP_409_CONFLICT: {"description": "Duplicate vector ID"},
        status.HTTP_422_UNPROCESSABLE_CONTENT: {
            "description": "Invalid vector input or dimension mismatch"
        },
        status.HTTP_500_INTERNAL_SERVER_ERROR: {
            "description": "Internal storage error"
        },
    },
)
def add_vector(
    collection_name: str,
    payload: VectorCreateRequest,
    session: DbSession,
    current_tenant: RateLimitedTenantDep,
) -> VectorResponse:
    """Insert a single vector into a collection."""
    vector = VectorService(
        session,
        tenant_id=current_tenant.tenant_id,
    ).add_vector(
        collection_name,
        payload.to_domain(),
    )
    return VectorResponse.from_domain(vector)


@router.post(
    "/batch",
    status_code=status.HTTP_201_CREATED,
    response_model=VectorBatchCreateResponse,
    responses={
        status.HTTP_404_NOT_FOUND: {"description": "Collection not found"},
        status.HTTP_409_CONFLICT: {"description": "Duplicate vector ID"},
        status.HTTP_422_UNPROCESSABLE_CONTENT: {
            "description": "Invalid batch input or dimension mismatch"
        },
        status.HTTP_500_INTERNAL_SERVER_ERROR: {
            "description": "Internal storage error"
        },
    },
)
def add_vectors(
    collection_name: str,
    payload: VectorBatchCreateRequest,
    session: DbSession,
    current_tenant: RateLimitedTenantDep,
) -> VectorBatchCreateResponse:
    """Atomically insert a batch of vectors into a collection."""
    vectors = VectorService(
        session,
        tenant_id=current_tenant.tenant_id,
    ).add_vectors(
        collection_name,
        [item.to_domain() for item in payload.vectors],
    )
    return VectorBatchCreateResponse(
        inserted_count=len(vectors),
        vectors=[VectorResponse.from_domain(v) for v in vectors],
    )


@router.get(
    "/{vector_id}",
    status_code=status.HTTP_200_OK,
    response_model=VectorResponse,
    responses={
        status.HTTP_404_NOT_FOUND: {
            "description": "Collection or vector not found"
        },
        status.HTTP_422_UNPROCESSABLE_CONTENT: {
            "description": "Invalid collection name or vector ID"
        },
        status.HTTP_500_INTERNAL_SERVER_ERROR: {
            "description": "Internal storage error"
        },
    },
)
def get_vector(
    collection_name: str,
    vector_id: str,
    session: DbSession,
    current_tenant: RateLimitedTenantDep,
) -> VectorResponse:
    """Retrieve a vector by ID from the specified collection."""
    vector = VectorService(
        session,
        tenant_id=current_tenant.tenant_id,
    ).get_vector(collection_name, vector_id)
    return VectorResponse.from_domain(vector)


@router.delete(
    "/{vector_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={
        status.HTTP_404_NOT_FOUND: {
            "description": "Collection or vector not found"
        },
        status.HTTP_422_UNPROCESSABLE_CONTENT: {
            "description": "Invalid collection name or vector ID"
        },
        status.HTTP_500_INTERNAL_SERVER_ERROR: {
            "description": "Internal storage error"
        },
    },
)
def delete_vector(
    collection_name: str,
    vector_id: str,
    session: DbSession,
    current_tenant: RateLimitedTenantDep,
) -> Response:
    """Delete a vector by ID from the specified collection."""
    VectorService(
        session,
        tenant_id=current_tenant.tenant_id,
    ).delete_vector(collection_name, vector_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
