# VectorForge Rate Limiting & Usage Accounting

VectorForge enforces distributed, tenant-aware token-bucket rate limiting and
daily usage accounting backed by a dedicated `vectorforge-redis` instance.

## Redis Configuration

- Local opt-in URL: `redis://127.0.0.1:6380/0` (`VECTORFORGE_REDIS_URL`; automatic fallback applies **only** when `VECTORFORGE_ENVIRONMENT=local` and `VECTORFORGE_ALLOW_LOCAL_REDIS_DEFAULT=true`; staging and production fail fast if `VECTORFORGE_REDIS_URL` is omitted)
- Test isolation URL: `redis://127.0.0.1:6380/1` (`TEST_REDIS_URL`, explicitly required by Redis-dependent tests; must never point to DB `0` on dev Redis or port `6379`)
- Compose service: `vectorforge-redis` (`redis:7-alpine@sha256:c5d34a98396a4775e223c74e929162c35c5a2182901ba26b50ade939941ce14b`, AOF persistence,
  `noeviction`, `127.0.0.1:6380`, volume `vectorforge_redis_data`)
- Fails closed: if Redis is unavailable, protected routes return
  `503 Service Unavailable` without bypassing rate limits; `/health` remains
  operational.

## Configurable Token-Bucket Defaults

| Environment Variable | Default | Meaning |
|---|---:|---|
| `VECTORFORGE_RATE_LIMIT_TENANT_CAPACITY` | `300` | Tenant overall burst tokens |
| `VECTORFORGE_RATE_LIMIT_TENANT_REFILL` | `5.0` | Tenant overall refill (tokens/s) |
| `VECTORFORGE_RATE_LIMIT_KEY_CAPACITY` | `120` | API-key overall burst tokens |
| `VECTORFORGE_RATE_LIMIT_KEY_REFILL` | `2.0` | API-key overall refill (tokens/s) |
| `VECTORFORGE_RATE_LIMIT_TENANT_SEARCH_CAPACITY` | `60` | Tenant search burst tokens |
| `VECTORFORGE_RATE_LIMIT_TENANT_SEARCH_REFILL` | `1.0` | Tenant search refill (tokens/s) |
| `VECTORFORGE_RATE_LIMIT_KEY_SEARCH_CAPACITY` | `30` | API-key search burst tokens |
| `VECTORFORGE_RATE_LIMIT_KEY_SEARCH_REFILL` | `0.5` | API-key search refill (tokens/s) |

## Multi-Bucket Atomicity & Usage Retention

- A single Redis Lua script using Redis server `TIME` evaluates all applicable
  buckets (`tenant` + `api_key`, plus `search_tenant` + `search_api_key` for
  `/collections/{collection_name}/search`) before deducting any token.
- Rejected requests (`429 Too Many Requests` with `Retry-After` and
  `X-RateLimit-*` headers) do not partially consume tokens from other buckets.
- Daily UTC usage hashes (`attempted`, `permitted`, `rejected`, and bounded
  category breakdowns `collections`, `vectors`, `search`, `other`) expire after
  35 days (`3024000` seconds) and are readable internally via `UsageService`.
- Prometheus exposes only bounded labels on `vectorforge_rate_limit_rejections_total`
  (`scope`, `route_category`) and never records tenant or API-key identifiers.
