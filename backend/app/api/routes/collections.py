from fastapi import APIRouter, Response, status

from app.api.dependencies import DbSession, RateLimitedTenantDep
from app.api.schemas.collections import (
    CollectionCreateRequest,
    CollectionListResponse,
    CollectionResponse,
)
from app.services.collection_service import CollectionService

router = APIRouter(
    prefix="/collections",
    tags=["collections"],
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
    response_model=CollectionResponse,
    responses={
        status.HTTP_409_CONFLICT: {"description": "Duplicate collection name"},
        status.HTTP_422_UNPROCESSABLE_CONTENT: {
            "description": "Invalid collection parameters"
        },
        status.HTTP_500_INTERNAL_SERVER_ERROR: {
            "description": "Internal storage error"
        },
    },
)
def create_collection(
    payload: CollectionCreateRequest,
    session: DbSession,
    current_tenant: RateLimitedTenantDep,
) -> CollectionResponse:
    """Create a new vector collection."""
    record = CollectionService(
        session,
        tenant_id=current_tenant.tenant_id,
    ).create_collection(
        payload.name,
        payload.dimension,
    )
    return CollectionResponse.model_validate(record)


@router.get(
    "",
    status_code=status.HTTP_200_OK,
    response_model=CollectionListResponse,
    responses={
        status.HTTP_500_INTERNAL_SERVER_ERROR: {
            "description": "Internal storage error"
        },
    },
)
def list_collections(
    session: DbSession,
    current_tenant: RateLimitedTenantDep,
) -> CollectionListResponse:
    """List all persisted collections for the authenticated tenant."""
    records = CollectionService(
        session,
        tenant_id=current_tenant.tenant_id,
    ).list_collections()
    return CollectionListResponse(
        items=[CollectionResponse.model_validate(record) for record in records]
    )


@router.get(
    "/{collection_name}",
    status_code=status.HTTP_200_OK,
    response_model=CollectionResponse,
    responses={
        status.HTTP_404_NOT_FOUND: {"description": "Collection not found"},
        status.HTTP_422_UNPROCESSABLE_CONTENT: {
            "description": "Invalid collection name"
        },
        status.HTTP_500_INTERNAL_SERVER_ERROR: {
            "description": "Internal storage error"
        },
    },
)
def get_collection(
    collection_name: str,
    session: DbSession,
    current_tenant: RateLimitedTenantDep,
) -> CollectionResponse:
    """Retrieve a collection by name."""
    record = CollectionService(
        session,
        tenant_id=current_tenant.tenant_id,
    ).get_collection(collection_name)
    return CollectionResponse.model_validate(record)


@router.delete(
    "/{collection_name}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={
        status.HTTP_404_NOT_FOUND: {"description": "Collection not found"},
        status.HTTP_422_UNPROCESSABLE_CONTENT: {
            "description": "Invalid collection name"
        },
        status.HTTP_500_INTERNAL_SERVER_ERROR: {
            "description": "Internal storage error"
        },
    },
)
def delete_collection(
    collection_name: str,
    session: DbSession,
    current_tenant: RateLimitedTenantDep,
) -> Response:
    """Delete a collection and cascade-delete its vectors."""
    CollectionService(
        session,
        tenant_id=current_tenant.tenant_id,
    ).delete_collection(collection_name)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
