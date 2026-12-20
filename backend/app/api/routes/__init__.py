from fastapi import APIRouter

from app.api.routes.collections import router as collections_router
from app.api.routes.health import router as health_router
from app.api.routes.metrics import router as metrics_router
from app.api.routes.search import router as search_router
from app.api.routes.vectors import router as vectors_router

api_router = APIRouter()
api_router.include_router(health_router)
api_router.include_router(metrics_router)
api_router.include_router(collections_router)
api_router.include_router(vectors_router)
api_router.include_router(search_router)

__all__ = ["api_router"]
