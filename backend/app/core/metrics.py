from dataclasses import dataclass
from functools import lru_cache

from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram

# Latency buckets (in seconds) spanning sub-10ms, 10-100ms, 100ms-1s,
# multi-second, and slower persistent vector search / DB calls.
HTTP_REQUEST_DURATION_BUCKETS: tuple[float, ...] = (
    0.0025,
    0.005,
    0.01,
    0.025,
    0.05,
    0.1,
    0.25,
    0.5,
    1.0,
    2.5,
    5.0,
    10.0,
)

DB_QUERY_DURATION_BUCKETS: tuple[float, ...] = (
    0.0005,
    0.001,
    0.0025,
    0.005,
    0.01,
    0.025,
    0.05,
    0.1,
    0.25,
    0.5,
    1.0,
    2.5,
    5.0,
)

REDIS_COMMAND_DURATION_BUCKETS: tuple[float, ...] = (
    0.00025,
    0.0005,
    0.001,
    0.0025,
    0.005,
    0.01,
    0.025,
    0.05,
    0.1,
    0.25,
    0.5,
    1.0,
)

METRICS_ROUTE_PATH = "/metrics"
UNMATCHED_ROUTE_LABEL = "<unmatched>"

SQL_OPERATIONS = frozenset({"select", "insert", "update", "delete", "other"})
REDIS_COMMANDS = frozenset(
    {"rate_limit_eval", "pre_auth_rate_limit_eval", "info", "ping"}
)
SEARCH_METRICS = frozenset({"cosine", "euclidean", "manhattan"})
SEARCH_OUTCOMES = frozenset({"success", "failure"})
SEARCH_FAILURE_REASONS = frozenset(
    {"validation", "collection_not_found", "storage", "internal"}
)


@dataclass(frozen=True, slots=True)
class HttpMetrics:
    """Container holding all VectorForge Prometheus collectors."""

    registry: CollectorRegistry
    requests_total: Counter
    request_duration_seconds: Histogram
    requests_in_progress: Gauge
    rate_limit_rejections_total: Counter
    postgres_pool_size: Gauge
    postgres_pool_checked_out: Gauge
    postgres_pool_checked_in: Gauge
    postgres_pool_overflow: Gauge
    postgres_connection_checkouts_total: Counter
    postgres_connection_checkout_errors_total: Counter
    postgres_query_duration_seconds: Histogram
    postgres_query_failures_total: Counter
    redis_up: Gauge
    redis_memory_used_bytes: Gauge
    redis_connected_clients: Gauge
    redis_commands_processed_total: Gauge
    redis_command_duration_seconds: Histogram
    redis_command_errors_total: Counter
    search_duration_seconds: Histogram
    search_vectors_scanned_total: Counter
    search_failures_total: Counter
    process_resident_memory_bytes: Gauge
    process_cpu_percent: Gauge


def create_metrics(
    registry: CollectorRegistry | None = None,
) -> HttpMetrics:
    """Create Prometheus metrics collectors registered to ``registry``."""
    target_registry = registry or CollectorRegistry(auto_describe=True)

    requests_total = Counter(
        "vectorforge_http_requests_total",
        "Total completed HTTP requests processed by VectorForge.",
        labelnames=("method", "route", "status_code"),
        registry=target_registry,
    )
    request_duration_seconds = Histogram(
        "vectorforge_http_request_duration_seconds",
        "HTTP request latency in seconds.",
        labelnames=("method", "route"),
        buckets=HTTP_REQUEST_DURATION_BUCKETS,
        registry=target_registry,
    )
    requests_in_progress = Gauge(
        "vectorforge_http_requests_in_progress",
        "Number of HTTP requests currently in progress.",
        labelnames=("method", "route"),
        registry=target_registry,
    )
    rate_limit_rejections_total = Counter(
        "vectorforge_rate_limit_rejections_total",
        "Total HTTP requests rejected by rate limiting.",
        labelnames=("scope", "route_category"),
        registry=target_registry,
    )

    postgres_pool_size = Gauge(
        "vectorforge_postgres_pool_size",
        "Configured PostgreSQL SQLAlchemy connection pool size.",
        registry=target_registry,
    )
    postgres_pool_checked_out = Gauge(
        "vectorforge_postgres_pool_checked_out",
        "Currently checked-out PostgreSQL connections.",
        registry=target_registry,
    )
    postgres_pool_checked_in = Gauge(
        "vectorforge_postgres_pool_checked_in",
        "Currently idle checked-in PostgreSQL connections.",
        registry=target_registry,
    )
    postgres_pool_overflow = Gauge(
        "vectorforge_postgres_pool_overflow",
        "Current PostgreSQL connection pool overflow count.",
        registry=target_registry,
    )
    postgres_connection_checkouts_total = Counter(
        "vectorforge_postgres_connection_checkouts_total",
        "Total successful PostgreSQL connection pool checkouts.",
        registry=target_registry,
    )
    postgres_connection_checkout_errors_total = Counter(
        "vectorforge_postgres_connection_checkout_errors_total",
        "Total PostgreSQL connection checkout failures.",
        registry=target_registry,
    )
    postgres_query_duration_seconds = Histogram(
        "vectorforge_postgres_query_duration_seconds",
        "PostgreSQL SQL execution duration in seconds.",
        labelnames=("operation",),
        buckets=DB_QUERY_DURATION_BUCKETS,
        registry=target_registry,
    )
    postgres_query_failures_total = Counter(
        "vectorforge_postgres_query_failures_total",
        "Total failed PostgreSQL SQL statement executions.",
        labelnames=("operation",),
        registry=target_registry,
    )

    redis_up = Gauge(
        "vectorforge_redis_up",
        "Redis monitoring availability (1=up, 0=unavailable).",
        registry=target_registry,
    )
    redis_memory_used_bytes = Gauge(
        "vectorforge_redis_memory_used_bytes",
        "Redis reported used memory in bytes.",
        registry=target_registry,
    )
    redis_connected_clients = Gauge(
        "vectorforge_redis_connected_clients",
        "Number of currently connected Redis clients.",
        registry=target_registry,
    )
    redis_commands_processed_total = Gauge(
        "vectorforge_redis_commands_processed_total",
        "Cumulative commands processed reported by Redis INFO.",
        registry=target_registry,
    )
    redis_command_duration_seconds = Histogram(
        "vectorforge_redis_command_duration_seconds",
        "Redis command execution duration in seconds.",
        labelnames=("command",),
        buckets=REDIS_COMMAND_DURATION_BUCKETS,
        registry=target_registry,
    )
    redis_command_errors_total = Counter(
        "vectorforge_redis_command_errors_total",
        "Total failed Redis commands.",
        labelnames=("command",),
        registry=target_registry,
    )

    search_duration_seconds = Histogram(
        "vectorforge_search_duration_seconds",
        "End-to-end persistent exact search execution duration in seconds.",
        labelnames=("metric", "outcome"),
        buckets=HTTP_REQUEST_DURATION_BUCKETS,
        registry=target_registry,
    )
    search_vectors_scanned_total = Counter(
        "vectorforge_search_vectors_scanned_total",
        "Total persisted vectors evaluated during persistent exact search.",
        labelnames=("metric",),
        registry=target_registry,
    )
    search_failures_total = Counter(
        "vectorforge_search_failures_total",
        "Total failed persistent search calls by bounded failure reason.",
        labelnames=("reason",),
        registry=target_registry,
    )

    process_resident_memory_bytes = Gauge(
        "vectorforge_process_resident_memory_bytes",
        "Resident set size memory of the current VectorForge process in bytes.",
        registry=target_registry,
    )
    process_cpu_percent = Gauge(
        "vectorforge_process_cpu_percent",
        "Process CPU utilization percentage reported for VectorForge.",
        registry=target_registry,
    )

    return HttpMetrics(
        registry=target_registry,
        requests_total=requests_total,
        request_duration_seconds=request_duration_seconds,
        requests_in_progress=requests_in_progress,
        rate_limit_rejections_total=rate_limit_rejections_total,
        postgres_pool_size=postgres_pool_size,
        postgres_pool_checked_out=postgres_pool_checked_out,
        postgres_pool_checked_in=postgres_pool_checked_in,
        postgres_pool_overflow=postgres_pool_overflow,
        postgres_connection_checkouts_total=postgres_connection_checkouts_total,
        postgres_connection_checkout_errors_total=(
            postgres_connection_checkout_errors_total
        ),
        postgres_query_duration_seconds=postgres_query_duration_seconds,
        postgres_query_failures_total=postgres_query_failures_total,
        redis_up=redis_up,
        redis_memory_used_bytes=redis_memory_used_bytes,
        redis_connected_clients=redis_connected_clients,
        redis_commands_processed_total=redis_commands_processed_total,
        redis_command_duration_seconds=redis_command_duration_seconds,
        redis_command_errors_total=redis_command_errors_total,
        search_duration_seconds=search_duration_seconds,
        search_vectors_scanned_total=search_vectors_scanned_total,
        search_failures_total=search_failures_total,
        process_resident_memory_bytes=process_resident_memory_bytes,
        process_cpu_percent=process_cpu_percent,
    )


@lru_cache(maxsize=1)
def get_default_metrics() -> HttpMetrics:
    """Return the process-wide singleton Prometheus metrics instance."""
    return create_metrics()
