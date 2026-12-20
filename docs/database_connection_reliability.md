# VectorForge PostgreSQL Connection Reliability & Tuning

VectorForge configures PostgreSQL connection pooling, startup session timeouts,
and short-lived authentication sessions to prevent connection exhaustion under
concurrent search traffic.

## Pool & Timeout Configuration

All settings are configured via environment variables in `DatabaseConfig`:

| Environment Variable | Default | Validation Rule | Purpose |
|---|---:|---|---|
| `VECTORFORGE_DB_POOL_SIZE` | `5` | Integer `>= 1` | Persistent `QueuePool` connections per process |
| `VECTORFORGE_DB_MAX_OVERFLOW` | `10` | Integer `>= 0` | Temporary overflow connections above `pool_size` |
| `VECTORFORGE_DB_POOL_TIMEOUT_SECONDS` | `30` | Finite float/int `> 0` | Max seconds to wait for a connection checkout |
| `VECTORFORGE_DB_STATEMENT_TIMEOUT_MS` | `30000` | Integer `>= 1` | PostgreSQL per-statement execution timeout (ms) |
| `VECTORFORGE_DB_IDLE_IN_TRANSACTION_TIMEOUT_MS` | `60000` | Integer `>= 1` | PostgreSQL idle-in-transaction abort timeout (ms) |

### Timeout Trade-Offs

- Timeouts are applied via Psycopg startup `connect_args["options"]`
  (`-c statement_timeout=... -c idle_in_transaction_session_timeout=...`), so
  pooled connections retain them across commits, rollbacks, and pool checkins
  without issuing per-request `SET` statements.
- `VECTORFORGE_DB_STATEMENT_TIMEOUT_MS=30000` (30s) bounds runaway single SQL
  queries (`SELECT`, keyset batch fetches, bulk inserts, cascade deletes).
- `VECTORFORGE_DB_IDLE_IN_TRANSACTION_TIMEOUT_MS=60000` (60s) is intentionally
  higher than `statement_timeout` because persistent exact search streams
  vector batches inside a `REPEATABLE READ` transaction while computing Python
  distances between batch queries. Truly abandoned transactions still abort at
  60s rather than pinning MVCC snapshots indefinitely.

## Connection Budget & Multi-Worker Sizing

- **Maximum theoretical connections per application process:**
  `max_connections_per_worker = pool_size + max_overflow` (default: `5 + 10 = 15`).
- **Cluster total connections:**
  `total_max_connections = replicas * workers_per_replica * (pool_size + max_overflow)`
  (plus headroom for migrations and health probes).
- **Suggested budget calculation:** For PostgreSQL `max_connections = 100` (with
  `15` reserved for superuser/migrations/admin), an application budget of `85`
  connections across `4` single-worker replicas allows up to `21` total
  connections per worker (e.g., `VECTORFORGE_DB_POOL_SIZE=10`,
  `VECTORFORGE_DB_MAX_OVERFLOW=10`).

## Authentication vs. Search Session Ownership

- **Authentication (`get_current_tenant`):** Opens a short-lived `Session` from
  `get_auth_session_factory()`, resolves the immutable `AuthenticatedTenant`,
  and closes the `Session` immediately in `finally:` **before** Redis rate
  limiting and **before** route execution. No ORM objects leave auth.
- **Persistent Exact Search (`VectorSearchService.search`):** Opens its own
  dedicated `REPEATABLE READ` session and transaction spanning collection
  lookup, keyset vector streaming (`iter_vector_values`), and winning-ID
  hydration (`get_vectors_by_ids`), then closes it in `finally:`.
- Because authentication releases its connection first, an authenticated search
  never holds two simultaneous PostgreSQL connections.

## Observability Limitation

SQLAlchemy's `checkout` event fires *after* a connection is acquired from the
pool, so pure connection-pool wait duration is not separately measured by
`vectorforge_postgres_query_duration_seconds`.
