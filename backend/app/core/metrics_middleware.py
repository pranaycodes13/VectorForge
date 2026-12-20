import time
from collections.abc import Sequence

from starlette.routing import BaseRoute, Match
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.metrics import (
    METRICS_ROUTE_PATH,
    UNMATCHED_ROUTE_LABEL,
    HttpMetrics,
    get_default_metrics,
)


def _match_route_template(
    routes: Sequence[BaseRoute],
    scope: Scope,
) -> str | None:
    for route in routes:
        original_router = getattr(route, "original_router", None)
        if original_router is not None:
            match, _ = route.matches(scope)
            if match != Match.NONE:
                nested = _match_route_template(original_router.routes, scope)
                if nested is not None:
                    return nested
        else:
            match, _ = route.matches(scope)
            if match == Match.FULL:
                path_template = getattr(route, "path", None)
                if isinstance(path_template, str) and path_template:
                    return path_template
    return None


def resolve_http_route_template(scope: Scope) -> str:
    """Resolve the low-cardinality FastAPI route template from ASGI scope."""
    matched_route = scope.get("route")
    path_template = getattr(matched_route, "path", None)
    if isinstance(path_template, str) and path_template:
        return path_template

    app = scope.get("app")
    routes = getattr(app, "routes", None)
    if routes is not None:
        resolved = _match_route_template(routes, scope)
        if resolved is not None:
            return resolved

    return UNMATCHED_ROUTE_LABEL


class RequestMetricsMiddleware:
    """ASGI middleware recording bounded-cardinality Prometheus HTTP metrics."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        metrics: HttpMetrics | None = None,
    ) -> None:
        self.app = app
        self._explicit_metrics = metrics

    def _get_metrics(self, scope: Scope) -> HttpMetrics:
        if self._explicit_metrics is not None:
            return self._explicit_metrics
        app = scope.get("app")
        app_state = getattr(app, "state", None)
        state_metrics = getattr(app_state, "metrics", None)
        if isinstance(state_metrics, HttpMetrics):
            return state_metrics
        return get_default_metrics()

    async def __call__(
        self,
        scope: Scope,
        receive: Receive,
        send: Send,
    ) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        in_progress_route = resolve_http_route_template(scope)
        if in_progress_route == METRICS_ROUTE_PATH:
            await self.app(scope, receive, send)
            return

        method = str(scope.get("method", "UNKNOWN")).upper()
        metrics = self._get_metrics(scope)
        metrics.requests_in_progress.labels(
            method=method,
            route=in_progress_route,
        ).inc()

        start = time.perf_counter()
        status_code = 500

        async def send_with_status(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = int(message["status"])
            await send(message)

        try:
            await self.app(scope, receive, send_with_status)
        finally:
            duration = max(0.0, time.perf_counter() - start)
            metrics.requests_in_progress.labels(
                method=method,
                route=in_progress_route,
            ).dec()
            completed_route = resolve_http_route_template(scope)
            metrics.requests_total.labels(
                method=method,
                route=completed_route,
                status_code=str(status_code),
            ).inc()
            metrics.request_duration_seconds.labels(
                method=method,
                route=completed_route,
            ).observe(duration)
