import math

from fastapi import FastAPI, Request, status
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError

from app.core.exceptions import (
    AuthenticationError,
    AuthorizationError,
    CollectionNotFoundError,
    CollectionValidationError,
    DimensionMismatchError,
    DuplicateCollectionError,
    DuplicateVectorError,
    RateLimiterUnavailableError,
    RateLimitExceededError,
    StorageError,
    UnsupportedMetricError,
    VectorNotFoundError,
    VectorValidationError,
)
from app.core.logging import REQUEST_ID_HEADER


def _sanitize_validation_detail(value: object) -> object:
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    if isinstance(value, dict):
        return {k: _sanitize_validation_detail(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_sanitize_validation_detail(item) for item in value]
    if isinstance(value, Exception):
        return str(value)
    return value


def register_exception_handlers(app: FastAPI) -> None:
    """Register centralized domain-to-HTTP exception mappings."""

    @app.exception_handler(AuthenticationError)
    async def _handle_authentication_error(
        _request: Request,
        exc: AuthenticationError,
    ) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_401_UNAUTHORIZED,
            content={"detail": str(exc)},
            headers={"WWW-Authenticate": "Bearer"},
        )

    @app.exception_handler(AuthorizationError)
    async def _handle_authorization_error(
        _request: Request,
        exc: AuthorizationError,
    ) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_403_FORBIDDEN,
            content={"detail": str(exc)},
        )

    @app.exception_handler(RequestValidationError)
    async def _handle_request_validation_error(
        _request: Request,
        exc: RequestValidationError,
    ) -> JSONResponse:
        sanitized = jsonable_encoder(
            _sanitize_validation_detail(exc.errors())
        )
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content={"detail": sanitized},
        )

    @app.exception_handler(CollectionNotFoundError)
    @app.exception_handler(VectorNotFoundError)
    async def _handle_not_found(
        _request: Request,
        exc: Exception,
    ) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content={"detail": str(exc)},
        )

    @app.exception_handler(DuplicateCollectionError)
    @app.exception_handler(DuplicateVectorError)
    async def _handle_conflict(
        _request: Request,
        exc: Exception,
    ) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content={"detail": str(exc)},
        )

    @app.exception_handler(CollectionValidationError)
    @app.exception_handler(VectorValidationError)
    @app.exception_handler(DimensionMismatchError)
    @app.exception_handler(UnsupportedMetricError)
    async def _handle_validation_error(
        _request: Request,
        exc: Exception,
    ) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content={"detail": str(exc)},
        )

    @app.exception_handler(RateLimitExceededError)
    async def _handle_rate_limit_exceeded(
        _request: Request,
        exc: RateLimitExceededError,
    ) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            content={"detail": "Rate limit exceeded"},
            headers={
                "Retry-After": str(exc.retry_after),
                "X-RateLimit-Limit": str(exc.limit),
                "X-RateLimit-Remaining": str(exc.remaining),
                "X-RateLimit-Reset": str(exc.reset),
            },
        )

    @app.exception_handler(RateLimiterUnavailableError)
    async def _handle_rate_limiter_unavailable(
        _request: Request,
        _exc: RateLimiterUnavailableError,
    ) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={"detail": "Rate limiting service is unavailable"},
        )

    @app.exception_handler(StorageError)
    @app.exception_handler(SQLAlchemyError)
    async def _handle_storage_error(
        _request: Request,
        _exc: Exception,
    ) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={"detail": "Internal storage error"},
        )

    @app.exception_handler(Exception)
    async def _handle_unexpected_error(
        request: Request,
        _exc: Exception,
    ) -> JSONResponse:
        request_id = getattr(request.state, "request_id", None)
        headers = (
            {REQUEST_ID_HEADER: request_id}
            if isinstance(request_id, str)
            else None
        )
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={"detail": "Internal server error"},
            headers=headers,
        )
