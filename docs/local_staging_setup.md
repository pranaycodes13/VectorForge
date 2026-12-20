# VectorForge Zero-Budget Local Staging Guide

This setup lets you rehearse the hardened VectorForge API container in a staging-like configuration on your existing Windows Docker Desktop workstation without cloud hosting, a public domain, or duplicate PostgreSQL/Redis containers.

> [!IMPORTANT]
> **Local Rehearsal Only:** This topology exposes plain loopback HTTP on `127.0.0.1:8011` with no Caddy reverse proxy and no TLS. It provides logical data isolation on shared local PostgreSQL and Redis processes—**not** production infrastructure isolation, high availability, managed durability, or off-site encrypted backup resilience.

---

## 1. Architecture & Isolation Boundaries

| Resource | Development / Test | Local Staging Rehearsal | Production Staging (Separate) |
|---|---|---|---|
| **Compose File** | [docker-compose.yml](../docker-compose.yml) | [docker-compose.local-staging.yml](../docker-compose.local-staging.yml) | [docker-compose.production.yml](../docker-compose.production.yml) |
| **PostgreSQL DB** | `vectorforge` (dev), `vectorforge_test` (tests) on `:5435` | `vectorforge_staging` (`vectorforge-postgres:5432`, role `vectorforge_staging_app`) | External managed PostgreSQL (`sslmode=require`) |
| **Redis DB / Prefix** | DB `0` / `vf` (dev), DB `1` / `vftest_*` (tests) on `:6380` | DB `2` / `vfstage` (`vectorforge-redis:6379`) | External managed Redis (`rediss://`) / `vf` |
| **API Port & Binding** | Local dev `:8010` | Container `:8010` → host `127.0.0.1:8011` | Internal `api:8010` behind Caddy `:80`/`:443` |
| **Proxy Headers** | N/A | `--no-proxy-headers` (direct loopback peer IP) | `--proxy-headers` + `VECTORFORGE_TRUSTED_PROXY_CIDRS` |
| **OpenAPI Docs** | Enabled locally | Disabled (`VECTORFORGE_DOCS_ENABLED=false`) | Disabled (`VECTORFORGE_DOCS_ENABLED=false`) |

Container-hardening controls inherited from [Dockerfile](../backend/Dockerfile):
- Python `3.13.9`, non-root user `10001:10001`, `--workers 1`, `--no-access-log`.
- `read_only: true`, `/tmp` mounted as `noexec,nosuid` `tmpfs` (`64m`), `cap_drop: [ALL]`, `security_opt: [no-new-privileges:true]`, `mem_limit: 512m`.
- Joins external Docker network `vectorforge_default` directly to communicate with `vectorforge-postgres:5432` and `vectorforge-redis:6379`.

---

## 2. Environment & Secret Configuration

The repository includes sanitized [`.env.local-staging.example`](../.env.local-staging.example). Active values live in gitignored `.env.local-staging`:

- `VECTORFORGE_ENVIRONMENT=local` with `VECTORFORGE_ALLOW_LOCAL_REDIS_DEFAULT=false` (still requires explicit `VECTORFORGE_REDIS_URL`).
- `VECTORFORGE_REDIS_URL=redis://vectorforge-redis:6379/2` and `VECTORFORGE_REDIS_KEY_PREFIX=vfstage`.
- `DATABASE_URL=postgresql+psycopg://vectorforge_staging_app:<STAGING_APP_PASSWORD>@vectorforge-postgres:5432/vectorforge_staging`.
- Conservative 8 GB laptop pool sizing: `VECTORFORGE_DB_POOL_SIZE=3`, `VECTORFORGE_DB_MAX_OVERFLOW=2`, `VECTORFORGE_DB_POOL_TIMEOUT_SECONDS=5.0`.
- Dedicated local-only random `>= 32`-byte `VECTORFORGE_PREAUTH_IP_HASH_SECRET` (never reused from production).

> [!CAUTION]
> Because `vectorforge_staging` shares PostgreSQL port `5435` and Redis port `6380` on this 8 GB host alongside AgentFlow (`5434`/`6379`) and AsciiDoc (`5433`), never expose `127.0.0.1:8011` on `0.0.0.0` or the public internet.

---

## 3. Database Migration & Tenant Bootstrap (When Approved)

### Verify / Apply Alembic Migrations to Staging Only
Never run staging migrations against development `DATABASE_URL`. Explicitly pass the host-side `vectorforge_staging` URL:

```powershell
# From backend/ (set $env:STAGING_DATABASE_URL targeting localhost:5435/vectorforge_staging without printing credentials)
..\.venv\Scripts\alembic.exe -x url=$env:STAGING_DATABASE_URL upgrade head
```

Or use Python with `alembic.config.Config` targeting `postgresql+psycopg://<user>:<pw>@127.0.0.1:5435/vectorforge_staging` (matching Step 15.6.7 preparation).

### Bootstrap the First Local Staging Tenant Later
Do **not** copy development tenants, API keys, collections, or vectors. When ready to test authenticated endpoints:

```powershell
# From backend/ with $env:DATABASE_URL set ONLY to 127.0.0.1:5435/vectorforge_staging
..\.venv\Scripts\python.exe -m scripts.bootstrap_tenant --tenant-name vectorforge-local-staging --key-name staging-primary
```

Store the printed API key securely in your local password manager/test shell; never commit it to source control. Manage or revoke keys later using `python -m scripts.manage_tenant`.

---

## 4. Starting & Stopping Local Staging (After Explicit Approval)

Validate configuration without starting containers:

```powershell
docker compose --env-file .env.local-staging -f docker-compose.local-staging.yml config --quiet
```

Start **only** the local staging API container cleanly after approval:

```powershell
docker compose --env-file .env.local-staging -f docker-compose.local-staging.yml up -d --no-build
```

Verify health & readiness over loopback HTTP:

```powershell
curl.exe -sS http://127.0.0.1:8011/health
curl.exe -sS http://127.0.0.1:8011/health/ready
```

Stop and remove **only** the local staging API container afterward (never touch shared Postgres/Redis or `-v` volumes):

```powershell
docker compose --env-file .env.local-staging -f docker-compose.local-staging.yml down
```

---

## 5. Confirming Continued Isolation

After stopping staging, verify development (`vectorforge`, Redis DB `0` `vf:*`) and automated tests (`vectorforge_test`, Redis DB `1` `vftest_*`) remained isolated:

- Staging keys in Redis DB `2` are prefixed `vfstage:*`; DB `0` and DB `1` remain separate.
- Automated `pytest` runs continue targeting `TEST_DATABASE_URL` (`vectorforge_test`) and `TEST_REDIS_URL` (`127.0.0.1:6380/1`) and never touch `vectorforge_staging` or Redis DB `2`.

---

## 6. Explicit Non-Claims & Limitations

Local staging does **not** provide:
- Managed PostgreSQL high availability or multi-zone failover.
- Independent Redis infrastructure or isolated Redis memory/eviction budgets.
- Production backup durability or encrypted off-site backups.
- Public TLS / ACME certificate automation or Caddy reverse-proxy header/metrics enforcement.
- Multi-replica / production load-handling capacity.
