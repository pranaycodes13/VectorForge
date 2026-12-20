# VectorForge Prometheus HTTP Metrics

VectorForge exposes Prometheus-compatible HTTP metrics on `GET /metrics` in
Prometheus text exposition format (`text/plain; version=1.0.0; charset=utf-8`)
without opening a database session or querying PostgreSQL.

## Exported Metrics

1. `vectorforge_http_requests_total` (`Counter`, labels: `method`, `route`, `status_code`)
   Incremented once per completed HTTP request.
2. `vectorforge_http_request_duration_seconds` (`Histogram`, labels: `method`, `route`)
   Records end-to-end request duration in seconds via `time.perf_counter()`
   using buckets `(0.0025, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0)`
   covering sub-10ms probes through multi-second persistent search requests.
3. `vectorforge_http_requests_in_progress` (`Gauge`, labels: `method`, `route`)
   Incremented when request handling starts and decremented in a `finally`
   cleanup block across normal completion, HTTP errors, unhandled exceptions,
   and cancelled async tasks.

## Label Cardinality & Privacy Rules

- Only bounded labels (`method`, FastAPI `route` template or `<unmatched>`, and
  `status_code`) are emitted.
- Tenant IDs/names, API keys, collection names, vector IDs, request IDs, raw
  paths, query parameters, request bodies, metadata, and embeddings are never
  recorded in metric labels.
- `GET /metrics` excludes itself from HTTP metric recording to prevent
  self-observation recursion.

## Deployment Security Note

`GET /metrics` is exposed unauthenticated for local development. Before public
or production deployment, restrict `/metrics` to trusted monitoring
infrastructure via network policy, firewall rules, or reverse-proxy access
controls so internal operational telemetry is never exposed publicly.

## Resource & Search Monitoring

VectorForge also exports bounded-cardinality telemetry for:

- **PostgreSQL pool & SQL latency**: `vectorforge_postgres_pool_size`,
  `vectorforge_postgres_pool_checked_out`, `vectorforge_postgres_pool_checked_in`,
  `vectorforge_postgres_pool_overflow`, `vectorforge_postgres_connection_checkouts_total`,
  `vectorforge_postgres_connection_checkout_errors_total`,
  `vectorforge_postgres_query_duration_seconds{operation}`, and
  `vectorforge_postgres_query_failures_total{operation}`. Note: SQLAlchemy's
  `checkout` hook runs post-acquisition, so pure connection-pool wait latency
  is not separately measured.
- **Redis**: `vectorforge_redis_up`, `vectorforge_redis_memory_used_bytes`,
  `vectorforge_redis_connected_clients`, `vectorforge_redis_commands_processed_total`,
  `vectorforge_redis_command_duration_seconds{command}`, and
  `vectorforge_redis_command_errors_total{command}` updated via the periodic
  async `ResourceMonitor` task and rate-limiter evaluations.
- **Persistent search**: `vectorforge_search_duration_seconds{metric,outcome}`,
  `vectorforge_search_vectors_scanned_total{metric}`, and
  `vectorforge_search_failures_total{reason}`.
- **Process**: `vectorforge_process_resident_memory_bytes` and
  `vectorforge_process_cpu_percent` sampled via `psutil`.

