import time

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.logging import (
    MAX_REQUEST_ID_LENGTH,
    REQUEST_ID_HEADER,
    get_logger,
    reset_request_id,
    resolve_request_id,
    set_request_id,
)

_http_logger = get_logger("http")
_REQUEST_ID_HEADER_BYTES = REQUEST_ID_HEADER.lower().encode("ascii")


def _extract_request_id_header(scope: Scope) -> str | None:
    for header_name, header_value in scope.get("headers", ()):
        if header_name.lower() == _REQUEST_ID_HEADER_BYTES:
            if len(header_value) > MAX_REQUEST_ID_LENGTH:
                return None
            try:
                return header_value.decode("ascii")
            except UnicodeDecodeError:
                return None
    return None


def _resolve_route_template(scope: Scope) -> str:
    route = scope.get("route")
    path_template = getattr(route, "path", None)
    if isinstance(path_template, str) and path_template:
        return path_template
    return "<unmatched>"


class RequestTracingMiddleware:
    """ASGI middleware assigning request IDs and emitting JSON HTTP logs."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(
        self,
        scope: Scope,
        receive: Receive,
        send: Send,
    ) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        candidate_id = _extract_request_id_header(scope)
        request_id = resolve_request_id(candidate_id)
        scope.setdefault("state", {})["request_id"] = request_id

        token = set_request_id(request_id)
        start = time.perf_counter()
        status_code = 500

        async def send_with_request_id(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = int(message["status"])
                headers = [
                    (name, value)
                    for name, value in message.get("headers", ())
                    if name.lower() != _REQUEST_ID_HEADER_BYTES
                ]
                headers.append(
                    (_REQUEST_ID_HEADER_BYTES, request_id.encode("ascii"))
                )
                message["headers"] = headers
            await send(message)

        try:
            await self.app(scope, receive, send_with_request_id)
        except Exception as exc:
            duration_ms = round((time.perf_counter() - start) * 1000.0, 2)
            _http_logger.error(
                "http.request.failed",
                extra={
                    "event": "http.request.failed",
                    "request_id": request_id,
                    "method": scope.get("method", "UNKNOWN"),
                    "route": _resolve_route_template(scope),
                    "status_code": 500,
                    "duration_ms": duration_ms,
                    "exception_type": type(exc).__name__,
                },
            )
            raise
        else:
            duration_ms = round((time.perf_counter() - start) * 1000.0, 2)
            _http_logger.info(
                "http.request.completed",
                extra={
                    "event": "http.request.completed",
                    "request_id": request_id,
                    "method": scope.get("method", "UNKNOWN"),
                    "route": _resolve_route_template(scope),
                    "status_code": status_code,
                    "duration_ms": duration_ms,
                },
            )
        finally:
            reset_request_id(token)
