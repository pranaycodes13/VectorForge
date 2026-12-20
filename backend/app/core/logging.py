import json
import logging
import re
import sys
import uuid
from contextvars import ContextVar, Token
from datetime import UTC, datetime
from typing import Any

VECTORFORGE_LOGGER_NAME = "vectorforge"
REQUEST_ID_HEADER = "X-Request-ID"
MAX_REQUEST_ID_LENGTH = 36

_UUID_PATTERN = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)

_request_id_var: ContextVar[str | None] = ContextVar(
    "vectorforge_request_id",
    default=None,
)

_STANDARD_RECORD_ATTRS = frozenset(
    {
        "args",
        "asctime",
        "created",
        "exc_info",
        "exc_text",
        "filename",
        "funcName",
        "levelname",
        "levelno",
        "lineno",
        "module",
        "msecs",
        "message",
        "msg",
        "name",
        "pathname",
        "process",
        "processName",
        "relativeCreated",
        "stack_info",
        "taskName",
        "thread",
        "threadName",
    }
)


def get_request_id() -> str | None:
    """Return the active request ID for the current execution context."""
    return _request_id_var.get()


def set_request_id(request_id: str | None) -> Token[str | None]:
    """Bind a request ID to the current execution context."""
    return _request_id_var.set(request_id)


def reset_request_id(token: Token[str | None]) -> None:
    """Restore the previous request ID context using its ContextVar token."""
    _request_id_var.reset(token)


def resolve_request_id(candidate: str | None) -> str:
    """Return a valid canonical UUID, keeping a strict client UUID if valid."""
    if (
        isinstance(candidate, str)
        and len(candidate) == MAX_REQUEST_ID_LENGTH
        and _UUID_PATTERN.fullmatch(candidate) is not None
    ):
        return str(uuid.UUID(candidate))
    return str(uuid.uuid4())


class JsonLogFormatter(logging.Formatter):
    """Formats log records as single-line UTC ISO-8601 JSON objects."""

    def format(self, record: logging.LogRecord) -> str:
        timestamp = (
            datetime.fromtimestamp(record.created, tz=UTC).strftime(
                "%Y-%m-%dT%H:%M:%S."
            )
            + f"{int(record.msecs):03d}Z"
        )

        event = getattr(record, "event", None)
        if not isinstance(event, str) or not event:
            event = record.getMessage()

        payload: dict[str, Any] = {
            "timestamp": timestamp,
            "level": record.levelname,
            "logger": record.name,
            "event": event,
        }

        request_id = getattr(record, "request_id", None) or get_request_id()
        if request_id is not None:
            payload["request_id"] = request_id

        for key, value in record.__dict__.items():
            if (
                key in _STANDARD_RECORD_ATTRS
                or key in payload
                or key.startswith("_")
                or key == "event"
            ):
                continue
            payload[key] = value

        if record.exc_info and record.exc_info[0] is not None:
            payload.setdefault("exception_type", record.exc_info[0].__name__)

        return json.dumps(payload, default=str, ensure_ascii=False)


def configure_logging(level: int | str = logging.INFO) -> logging.Logger:
    """Configure the VectorForge JSON logger without duplicating handlers."""
    logger = logging.getLogger(VECTORFORGE_LOGGER_NAME)
    logger.setLevel(level)
    logger.propagate = False
    logger.disabled = False

    prefix = f"{VECTORFORGE_LOGGER_NAME}."
    for logger_name, existing_logger in list(
        logging.Logger.manager.loggerDict.items()
    ):
        if logger_name.startswith(prefix) and isinstance(
            existing_logger, logging.Logger
        ):
            existing_logger.disabled = False

    has_json_handler = any(
        getattr(handler, "_vectorforge_json_handler", False)
        for handler in logger.handlers
    )
    if not has_json_handler:
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(JsonLogFormatter())
        handler._vectorforge_json_handler = True  # type: ignore[attr-defined]
        logger.addHandler(handler)

    return logger


def get_logger(name: str) -> logging.Logger:
    """Return a child logger under the VectorForge logging namespace."""
    full_name = (
        name
        if name == VECTORFORGE_LOGGER_NAME
        or name.startswith(f"{VECTORFORGE_LOGGER_NAME}.")
        else f"{VECTORFORGE_LOGGER_NAME}.{name}"
    )
    child_logger = logging.getLogger(full_name)
    child_logger.disabled = False
    return child_logger
