# VectorForge Health Probes, Redis Environment Config, and Lifecycle

## Liveness vs. Readiness

- **`GET /health` (Liveness):** Returns HTTP `200` (`{"status": "ok", "service": "vectorforge"}`) whenever the FastAPI process is alive. It does **not** touch PostgreSQL or Redis and remains `200` during dependency outages.
- **`GET /health/ready` (Readiness):** Concurrently verifies both PostgreSQL and Redis connectivity within a bounded timeout (`VECTORFORGE_READINESS_TIMEOUT_SECONDS`, default `5.0`s). Both endpoints are public (not behind authentication or rate limiting).
  - **PostgreSQL check:** Executes `SELECT 1` inside a worker thread using a short-lived `Session` from `get_readiness_session_factory()`, closing the `Session` in `finally:` on both success and failure.
  - **Redis check:** Executes `await redis_client.ping()` on the shared application Redis pool without creating an extra client/pool or mutating keys.
  - **Healthy response (`200 OK`):**
    `{"status": "ready", "checks": {"postgres": "ok", "redis": "ok"}}`
  - **Unhealthy / timed-out response (`503 Service Unavailable`):**
    `{"status": "not_ready", "checks": {"postgres": "ok"|"unavailable", "redis": "ok"|"unavailable"}}`
    Always evaluates both dependencies and never returns URLs, credentials, SQL, or driver errors.
- Readiness probes are independent of the background `ResourceMonitor` polling cycle (`15.0`s default).

## Fail-Fast Redis Configuration

- `VECTORFORGE_ENVIRONMENT` allowed values: `local`, `development`, `test`, `staging`, `production` (unknown values fail fast).
- When `VECTORFORGE_REDIS_URL` is explicitly configured (`redis://` or `rediss://`), it is validated without exposing credentials and used directly.
- When `VECTORFORGE_REDIS_URL` is missing, localhost fallback (`redis://127.0.0.1:6380/0`) is allowed **only** if **both** `VECTORFORGE_ENVIRONMENT=local` and `VECTORFORGE_ALLOW_LOCAL_REDIS_DEFAULT=true` are set.
- Missing `VECTORFORGE_REDIS_URL` in `development`, `test`, `staging`, `production`, unset mode, or `local` without opt-in fails fast with `RateLimiterUnavailableError`. Staging and production deployments **must** supply an explicit `VECTORFORGE_REDIS_URL`.

## Lifespan Startup & Shutdown Isolation

- `create_app()` configures application state lazily without opening DB connections, Redis sockets, or background tasks.
- Startup (`_lifespan`) initializes the shared Redis client and starts `ResourceMonitor`; if partial startup fails, initialized resources are cleaned up before re-raising the original error.
- Shutdown executes three independent guarded cleanup steps in order:
  1. Stop `ResourceMonitor` (cancels and awaits the background monitoring task).
  2. Close the shared async Redis client/pool (`await close_redis_client(...)`).
  3. Dispose the SQLAlchemy engine **only if initialized** (`currsize > 0`), clearing cached factories afterward.
- A failure in any cleanup step is logged cleanly (error type only, never credentials or customer data) without blocking subsequent cleanup steps, and unexpected cleanup errors propagate when no runtime exception is already active.

## Remaining Deferred Deployment Requirements

API `Dockerfile` packaging, TLS termination, reverse-proxy/auth controls around `/metrics`, key revocation/tenant admin CLI, pre-auth rate limiting, and backup/restore runbooks remain outside this milestone.
