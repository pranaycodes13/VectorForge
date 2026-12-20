from fastapi import APIRouter, Request, Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from app.core.metrics import HttpMetrics, get_default_metrics

router = APIRouter(tags=["observability"])


@router.get("/metrics", include_in_schema=False)
def prometheus_metrics(request: Request) -> Response:
    """Expose Prometheus HTTP metrics without querying the database.

    Security note: restrict access to trusted monitoring infrastructure via
    network policy or reverse-proxy controls before public deployment.
    """
    state_metrics = getattr(request.app.state, "metrics", None)
    metrics = (
        state_metrics
        if isinstance(state_metrics, HttpMetrics)
        else get_default_metrics()
    )
    payload = generate_latest(metrics.registry)
    return Response(content=payload, media_type=CONTENT_TYPE_LATEST)
