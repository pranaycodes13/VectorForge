# Step 15.6.21 — Container Build, Runtime Hardening & Deployment Readiness

**Date:** 2026-12-19  
**Milestone:** VectorForge Step 15.6.21 (Container Build, Runtime Hardening & Deployment Readiness)  
**Target Release-Candidate Image:** `vectorforge-api:15.6.21-rc1` (`sha256:4201f679e74f18c41abe1e70c187b25fac8a8fee7a3c4283fa7b730f5b2f8be5`)  
**Alembic Schema Head Verified:** `7f3c2a9b41e0` (`pgvector` `1.0.0`, canonical `float32`)

---

## A. Executive Verdict

**VERDICT: `PASS` (Local Deployment-Readiness Validated; Production Infrastructure Not Deployed)**

The integrated `pgvector` + canonical `float32` VectorForge application packages cleanly into a hardened multi-stage non-root container (`vectorforge-api:15.6.21-rc1`), runs with `read_only` root filesystem, zero Linux capabilities (`CapEff=0`), `no-new-privileges:true`, bounded CPU/memory/PIDs (`1` vCPU, `512 MiB`, `128` PIDs), and passes all 19 runtime API, tenant-isolation, numeric-contract, observability, filesystem, and `SIGTERM` shutdown/restart checks against isolated PostgreSQL 17.12 (`pgvector 1.0.0`) and dedicated Redis `7.4.12`.

All original infrastructure (`vectorforge-postgres`, `vectorforge-redis`, and stopped `vectorforge-api-local-staging`) remained completely untouched.

---

## B. Host, Toolchain, and Preflight Inventory

| Item | Observed Value |
|---|---|
| OS / Host | Windows 10 (`8,297,572 KB` / ~`7.91 GiB` physical RAM; `666,188 KB` free at preflight) |
| Disk `C:` | `211.80 GiB` used, `25.30 GiB` free |
| Git Branch | `master` (submodules `.gitmodules`, `legacy/Your-OWN-AI` staged; workspace artifacts/docs untracked) |
| Docker Engine | `29.7.2` (`linux/amd64`, Docker Desktop WSL2 VM: `4,060,663,808` bytes / `3.782 GiB` allocated, `4` vCPUs) |
| Docker Compose | `v5.4.0` |
| Isolated PostgreSQL | `vectorforge-pgvector-dr-rehearsal` (`7263140c95e3`, `pgvector/pgvector:1.0.0-pg17@sha256:5b07d56d9dff59b4dcfa6bb385f1870c9c4a2f30389bab4444e8d361e0739061`, `127.0.0.1:5437`, network `vectorforge-pgvector-dr-net`) |
| Isolated Redis | `vectorforge-redis-integration` (`211c2f53e6ca`, `redis:7-alpine@sha256:c5d34a98396a4775e223c74e929162c35c5a2182901ba26b50ade939941ce14b`, Redis `7.4.12`, `127.0.0.1:6381`) |
| Untouched Original Postgres | `vectorforge-postgres` (`fb9485aad1bc`, `postgres:17-alpine`, `127.0.0.1:5435`, `RestartCount=0`, network `vectorforge_default`) |
| Untouched Original Redis | `vectorforge-redis` (`63c1c405c2f2`, `redis:7-alpine`, `127.0.0.1:6380`, `RestartCount=0`, network `vectorforge_default`) |
| Untouched Staging API | `vectorforge-api-local-staging` (`e1925cf8b3d2`, `vectorforge-api:local-staging`, `Exited (255)`, `RestartCount=0`, network `vectorforge_default`) |

### Database Baseline Verification (`127.0.0.1:5437`, Read-Only)

- **Role:** `vectorforge_integration_app` (`rolsuper=False`, `rolcreatedb=False`, `rolcreaterole=False`, `rolinherit=False`, `rolbypassrls=False`).
- **Grants (`public` schema):** `SELECT` only on `alembic_version`; `SELECT, INSERT, UPDATE, DELETE` on `tenants`, `api_keys`, `collections`, `vectors`.
- **`vectorforge_restore_test_int_app`:** `pgvector 1.0.0`, Alembic `7f3c2a9b41e0`, `5` vectors (`2` tenants, `6` API keys, `3` collections).
- **`vectorforge_restore_test_int_bmk`:** `pgvector 1.0.0`, Alembic `7f3c2a9b41e0`, `22,008` vectors (`1` tenant, `4` API keys, `7` collections).

---

## C. Dockerfile, Build Context & Production Config Audit

1. **Multi-Stage Build ([backend/Dockerfile](../backend/Dockerfile)):**
   - Base image pinned by immutable digest: `python:3.13.9-slim@sha256:326df678c20c78d465db501563f42a4afe33a1f2bf5406a1d56b0e86`.
   - `builder` stage installs strictly pinned [backend/requirements.prod.txt](../backend/requirements.prod.txt) into `/opt/venv` with `--no-cache-dir` and verifies consistency with `pip check`.
   - Runtime stage creates non-root user/group `vectorforge` (`10001:10001`), copies only `/opt/venv`, `alembic.ini`, `alembic/`, `app/`, and `scripts/` owned by `root:root` (`chmod -R a+rX`), drops privileges to `USER 10001:10001`, sets `PYTHONDONTWRITEBYTECODE=1`, `PYTHONUNBUFFERED=1`, `PYTHONFAULTHANDLER=1`, exposes port `8010`, configures a `HEALTHCHECK` against `http://127.0.0.1:8010/health`, and runs `python -m uvicorn app.main:app --host 0.0.0.0 --port 8010 --workers 1 --no-access-log --proxy-headers`.
2. **Build-Context Exclusions ([backend/.dockerignore](../backend/.dockerignore)):**
   - Excludes `__pycache__/`, `*.py[cod]`, `.pytest_cache/`, `.ruff_cache/`, `.mypy_cache/`, `.coverage*`, `coverage.xml`, `htmlcov/`, `tests/`, `.venv/`, `.env`, `.env.*`, `.git/`, `*.log`, `*.sqlite*`.
   - Resulting BuildKit context upload: `261.51 kB` (despite `3.47 MiB` total files under `backend/`).
3. **Zero Startup Migrations:**
   - [backend/app/main.py](../backend/app/main.py) (`create_app()` and `_lifespan()`) initializes Redis, Prometheus metrics, and lazy DB session factories without executing Alembic migrations; schema upgrades remain explicit operator CLI steps (`alembic upgrade head`).
4. **Production Compose & Reverse Proxy ([docker-compose.production.yml](../docker-compose.production.yml), [docker/Caddyfile](../docker/Caddyfile), [.env.production.example](../.env.production.example)):**
   - `api` uses `expose: ["8010"]` (no host port publishing), `read_only: true`, `init: true`, `/tmp:rw,noexec,nosuid,size=64m`, `cap_drop: [ALL]`, `security_opt: [no-new-privileges:true]`, `VECTORFORGE_ALLOW_LOCAL_REDIS_DEFAULT: "false"`, `VECTORFORGE_DOCS_ENABLED: "false"`, and fail-fast required env assertions (`DATABASE_URL`, `VECTORFORGE_REDIS_URL`, `VECTORFORGE_ALLOWED_HOSTS`, `VECTORFORGE_TRUSTED_PROXY_CIDRS`, `FORWARDED_ALLOW_IPS`, `VECTORFORGE_PREAUTH_IP_HASH_SECRET`).
   - `caddy` uses pinned `caddy:2.11.7-alpine@sha256:e70b164da81ef698b3ad19af799ea6086ce6d9e48ed4079eb9fe26f6fbf14ee5`, `read_only: true`, `cap_drop: [ALL]`, `cap_add: [NET_BIND_SERVICE]`, `no-new-privileges:true`, persistent named volumes `caddy_data` and `caddy_config`, HSTS/XSS/frame headers, and `@blocked_metrics` returning `404` for `/metrics` and `/metrics/*` before `reverse_proxy api:8010`.
   - *Audit note:* `docker-compose.production.yml` leaves memory/PID limits unset by default so production host sizing can be chosen per deployment; on constrained hosts (such as an `8 GiB` workstation), operators should apply `mem_limit: 512m`, `cpus: "1.0"`, and `pids_limit: 128` (as verified in runtime testing below).

---

## D. Release-Candidate Build & Image Inspection

- **Command:** `docker build -t vectorforge-api:15.6.21-rc1 -f backend/Dockerfile backend`
- **Outcome:** Exit `0` in `205.30s` (`pip check`: `No broken requirements found.`).
- **Image ID:** `sha256:4201f679e74f18c41abe1e70c187b25fac8a8fee7a3c4283fa7b730f5b2f8be5`
- **Size:** `387 MB` Docker virtual size (`89,537,375` bytes config/compressed manifest size)
- **Architecture / OS:** `linux/amd64`
- **Runtime User / WorkDir:** `10001:10001` / `/app`
- **Python Version:** `3.13.9`
- **Installed Distributions (`31` total, matching `backend/requirements.prod.txt`):** Includes `alembic==1.20.1`, `fastapi==0.167.0`, `numpy==2.5.5`, `pgvector==0.5.1`, `prometheus_client==0.26.0`, `psutil==7.2.2`, `psycopg==3.3.10`, `psycopg-binary==3.3.10`, `pydantic==2.14.4`, `pydantic-settings==2.16.4`, `redis==8.2.0`, `SQLAlchemy==2.1.10`, `uvicorn==0.56.0` (no `pytest`, `ruff`, `httpx`, `coverage`, or compiler packages).
- **Inside-Container Artifact Check (`--read-only`):** `/app` entries = `['alembic', 'alembic.ini', 'app', 'scripts']`; `gcc=None`, `curl=None`, `git=None`; `0` `.env`, test, cache, or dump files inside `/app`.
- **Vulnerability Scanner Status:** `trivy` is not installed locally; `docker scout quickview` (CLI `v1.24.0`) stalled at `Storing image for indexing` after `30s` and was cancelled rather than forcing external network downloads or upgrading CLI tooling.

---

## E. Isolated Network Topology & Hardened Runtime Execution

To guarantee strict separation from `vectorforge_default` (`vectorforge-postgres` and `vectorforge-redis`), a dedicated bridge network `vectorforge-deploy-validation-net` (`172.25.0.0/16`) was created and attached to `vectorforge-redis-integration` (`172.25.0.2`). `vectorforge-api-deploy-validation` was attached solely to:

- `vectorforge-deploy-validation-net` (`172.25.0.3`, reaching `vectorforge-redis-integration:6379/1`, prefix `vfdeploy21_20261219`)
- `vectorforge-pgvector-dr-net` (`172.24.0.3`, reaching `vectorforge-pgvector-dr-rehearsal:5432/vectorforge_restore_test_int_app` as `vectorforge_integration_app`)

Container hardening flags verified via `docker inspect` and `docker exec`:

- `ReadOnly=true`, `/tmp` mounted `tmpfs` (`rw,nosuid,nodev,noexec,size=65536k`)
- `CapDrop=["ALL"]` (`CapInh=0`, `CapPrm=0`, `CapEff=0`)
- `SecurityOpt=["no-new-privileges:true"]` (`NoNewPrivs=1`)
- `Memory=536870912` (`512 MiB`), `NanoCpus=1000000000` (`1` CPU), `PidsLimit=128`, `RestartPolicy=no`, `--init`
- `Ports={"8010/tcp":null}` (zero host ports published)
- `uid=10001 gid=10001` (`vectorforge`)

### Runtime Verification Results (19 Checks — All Passed)

| # | Check | Observed Result |
|---|---|---|
| 01 | `GET /health` | `200` (`{"status": "ok", "service": "vectorforge"}`) |
| 02 | `GET /health/ready` | `200` (`{"status": "ready", "checks": {"postgres": "ok", "redis": "ok"}}`) |
| 03 | OpenAPI disabled (`VECTORFORGE_DOCS_ENABLED=false`) | `/docs`: `404`, `/redoc`: `404`, `/openapi.json`: `404` |
| 04 | Internal Prometheus `GET /metrics` | `200` (`14,877` bytes, includes `vectorforge_http_requests_total`, `vectorforge_postgres_pool_size`) |
| 05 | `TrustedHostMiddleware` (`Host: evil.example.com`) | `400` rejected |
| 06 | Unauthenticated `GET /collections` | `401` |
| 07 | Invalid API key | `401` |
| 08 | Revoked API key | `401` |
| 09 | Authenticated `POST /collections` + rate-limit headers | `201`, `X-RateLimit-*` headers present |
| 10 | Cross-tenant `GET /collections/{name}` | `404` |
| 11 | Vector insert + canonical `float32` readback (`GET`) | `201` / `200`, readback values match `np.float32` |
| 12 | Numeric contract & dimension rejection (`dim`, underflow `1e-46`, overflow `1e39`) | `422`, `422`, `422` |
| 13 | Exact database-side search (`cosine`, `euclidean`, `manhattan`) | `200` on all 3 metrics, expected Top-K ranking (`v2` first) |
| 14 | Zero-vector contract (`cosine` zero query / zero candidate; `euclidean` & `manhattan` zero vectors) | Cosine zero query `422`; zero candidate insert `201`; cosine search w/ zero candidate `422`; Euclidean `200`; Manhattan `200` |
| 15 | `DELETE /collections/{name}` + post-delete `GET` | `204` then `404` |
| 16 | Redis namespace isolation (`127.0.0.1:6381`, DB `0` & DB `1`) | DB `0`: `0` keys; DB `1`: `11` keys, all prefixed `vfdeploy21_20261219:` (`0` foreign keys); cleaned to `0` after validation |
| 17 | Read-only rootfs & dropped capabilities (`docker exec`) | Writing `/app/probe` fails (`Errno 30: Read-only file system`); `/tmp/probe_rw` succeeds (`noexec,nosuid,nodev`); `CapEff=0`, `NoNewPrivs=1` |
| 18 | Structured JSON logging & zero startup migrations | UTC ISO-8601 JSON logs with `request_id`, no secrets, no Alembic startup calls |
| 19 | Graceful `SIGTERM` stop & restart recovery | `docker stop -t 15` completed in `0.83s` (`Application shutdown complete`, `Finished server process [7]`, `OOMKilled=false`, `ExitCode=143`); restart recovered to `healthy` and `GET /health/ready` returned `200` (`RestartCount=0`) |

*Temporary test data hygiene:* Temporary tenants `deploy-val-tenant-%` were deleted from `vectorforge_restore_test_int_app`, restoring exact baseline counts `(2 tenants, 6 API keys, 3 collections, 5 vectors)`, and `vfdeploy21_20261219:*` keys were scanned and deleted from integration Redis DB `1` (`0` remaining). `vectorforge-api-deploy-validation` was stopped cleanly after testing to preserve workstation memory headroom.

---

## F. Compose, Caddy, and Code Verification Gates

| Check | Command | Exit Code | Result |
|---|---|---|---|
| Production Compose syntax | `docker compose --env-file ...\.env.compose-check -f docker-compose.production.yml config --quiet` | `0` | Valid Compose schema (using sanitized placeholder env file) |
| Caddyfile syntax & adaptation | `docker run --rm --pull=never -e DOMAIN=api.example.com -e ACME_EMAIL=ops@example.com -v ${PWD}\docker\Caddyfile:/etc/caddy/Caddyfile:ro caddy:2.11.7-alpine@... caddy validate --config /etc/caddy/Caddyfile` | `0` | `Valid configuration` |
| Production HTTP/Staging config tests | `.\.venv\Scripts\pytest.exe -q backend/tests/unit/test_production_http_security.py backend/tests/unit/test_local_staging_config.py` | `0` | `87 passed in 5.05s` |
| Backend Ruff lint | `Push-Location backend; ..\.venv\Scripts\ruff.exe check .; Pop-Location` | `0` | `All checks passed!` (`0` errors) |

*(Note: running `ruff check .` from repository root flags 105 pre-existing import-order/unused-`noqa` lint items in root `scripts/`, `tests/experiments/`, and older migration files; `backend/` lint configuration passes cleanly with `0` errors.)*

---

## G. 8 GiB Workstation Resource Budget

Measured Docker Desktop Linux VM ceiling: **`3.782 GiB` (`4,060,663,808` bytes)** out of **`7.91 GiB`** host RAM.

| Service / Container | Role | Observed Memory / Cap | Observed PIDs |
|---|---|---:|---:|
| `vectorforge-api-deploy-validation` | Hardened RC API (`--workers 1`) | `81.29 MiB` idle -> `88.84 MiB` active / `512 MiB` | `7` / `128` |
| `vectorforge-pgvector-dr-rehearsal` | PostgreSQL 17.12 + pgvector 1.0.0 | `224.6 MiB` / `512 MiB` | `6` |
| `vectorforge-redis-integration` | Redis 7.4.12 | `4.21 MiB` / `128 MiB` | `6` |
| **Isolated VectorForge Validation Stack Total** | **API + PG17 + Redis** | **`~317.7 MiB` active (`1.15 GiB` cap sum)** | **`19`** |
| Concurrent non-target containers observed | `vectorforge-postgres` (`100.3 MiB`), `vectorforge-redis` (`5.64 MiB`), `wine_*` (`219.5 MiB`), `agentflow-*` (`43.9 MiB`), `asciidoc_pgvector` (`44.75 MiB`) | `~414.1 MiB` active | `43` |

**Workstation operational guidance:** Avoid concurrent multi-image Docker builds (`--no-cache` or parallel builds) when ~`414 MiB` of unrelated containers are already running inside the `3.782 GiB` Docker VM, and keep `vectorforge-api` pinned at `--workers 1` (`mem_limit: 512m`, `pids_limit: 128`).

---

## H. Production Pre-Cutover Checklist (Runbook)

Before promoting `vectorforge-api:15.6.21-rc1` (or equivalent immutable digest) to an external host:

1. **Secrets & `.env.production`:** Populate from [.env.production.example](../.env.production.example) outside Git; set TLS `DATABASE_URL` (`?sslmode=require`), TLS `VECTORFORGE_REDIS_URL` (`rediss://...`), explicit `VECTORFORGE_ALLOWED_HOSTS`, `VECTORFORGE_TRUSTED_PROXY_CIDRS` / `FORWARDED_ALLOW_IPS`, `VECTORFORGE_DOCS_ENABLED=false`, `VECTORFORGE_ALLOW_LOCAL_REDIS_DEFAULT=false`, and a fresh `>= 32`-byte `VECTORFORGE_PREAUTH_IP_HASH_SECRET`.
2. **Database Backup & Explicit Migration:** Take a verified PostgreSQL logical backup before running `alembic upgrade head` explicitly against target PostgreSQL 17 + pgvector `1.0.0` (never rely on container startup migrations).
3. **Least-Privilege Runtime Role:** Confirm the application database role is `NOSUPERUSER`, `NOCREATEDB`, `NOCREATEROLE`, `NOREPLICATION`, `NOINHERIT`, and has `SELECT`-only access to `alembic_version`.
4. **Compose Validation & Launch:** Validate with `docker compose --env-file .env.production -f docker-compose.production.yml config --quiet`, verify `caddy` volumes (`caddy_data`, `caddy_config`) and firewall rules (expose only ports `80`/`443`), and verify `/health`, `/health/ready`, and external `/metrics` `404` after cutover.
5. **Cleanup of Temporary Step 15.6.21 Artifacts (Optional Post-Review):** `vectorforge-api-deploy-validation`, `vectorforge-deploy-validation-net`, and `<external-backup-root>\deploy-validation-20261219\` exist solely for this milestone validation and do not affect Step 15.6.19/15.6.20 backups or original services.
