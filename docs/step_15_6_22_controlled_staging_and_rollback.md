# Step 15.6.22 — Controlled Staging Deployment & Rollback Rehearsal

**Date:** 2026-12-19  
**Milestone:** VectorForge Step 15.6.22 (Controlled Local Staging Deployment & Coordinated Rollback Rehearsal)  
**Deployed Release Candidate:** `vectorforge-api:15.6.21-rc1` (`sha256:4201f679e74f18c41abe1e70c187b25fac8a8fee7a3c4283fa7b730f5b2f8be5`)  
**Loopback Staging Slot:** `http://127.0.0.1:8016` (`vectorforge-api-staging-20261219`, active & `healthy`)  
**Database Schema Revision:** `7f3c2a9b41e0` (`pgvector` `1.0.0`, canonical `float32`)

---

## A. Staging Deployment Verdict

**VERDICT: `PASS`**

All acceptance gates for controlled local staging deployment (`vectorforge-api-staging-20261219` at `127.0.0.1:8016`) and genuine coordinated application + database rollback (**Strategy B**, using the verified legacy `vectorforge-api:local-staging` image against a separately restored `04e499ce2ac0` float64 rollback database on `127.0.0.1:8017`) passed with zero failures. Original `vectorforge-postgres` (`127.0.0.1:5435`), original `vectorforge-redis` (`127.0.0.1:6380`), stopped `vectorforge-api-local-staging` (`Exit=255`), and existing backup archives remained untouched.

---

## B. Release-Candidate Image Identity

- **Tag / ID:** `vectorforge-api:15.6.21-rc1` (`sha256:4201f679e74f18c41abe1e70c187b25fac8a8fee7a3c4283fa7b730f5b2f8be5`)
- **Platform / Size:** `linux/amd64`, `387 MB` Docker virtual size (`89,537,375` bytes config)
- **User / WorkDir / Port:** `10001:10001` / `/app` / `8010/tcp`
- **Command:** `["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8010", "--workers", "1", "--no-access-log", "--proxy-headers"]`
- **Source modifications during Step 15.6.22:** None (`0` application code edits).

---

## C. Host and Docker Resource State at Preflight

| Resource | Preflight Measurement |
|---|---|
| Host OS / Memory | Windows 10, `8,297,572 KB` (~`7.91 GiB`) physical RAM (`740,124 KB` free) |
| Disk `C:` | `213.04 GiB` used, `24.07 GiB` free |
| Docker / Compose | Docker Engine `29.7.2` (`linux/amd64`), Docker Compose `v5.4.0` |
| Docker Desktop VM | `4,060,663,808` bytes (`3.782 GiB`), `4` vCPUs |
| Host Port `8016` | Confirmed unbound before deployment |

---

## D. Staging Database Source Archive & Manifest

- **Source Archive:** `<external-backup-root>\pgvector-integration-20261218\vf_pg_20261218T205128Z_1826abcb.dump`
- **Manifest:** `vf_pg_20261218T205128Z_1826abcb.manifest.json`
- **Source DB:** `127.0.0.1:5437/vectorforge_restore_test_int_app`
- **pg_dump Version:** `pg_dump (PostgreSQL) 17.12 (Debian 17.12-1.pgdg13+1)` (`13,643` bytes, `32` TOC entries)
- **Verified SHA-256:** `f69b6c8571e6cf6acf853d6e92fb85c16d08c0d57b7848b6eab4043741720863` (exact match)
- **Alembic Revision:** `7f3c2a9b41e0`
- **Schema Verification (`pg_restore -s` & `verify_postgres_backup`):** `CREATE EXTENSION IF NOT EXISTS vector`, `vector_id text NOT NULL COLLATE pg_catalog."C"`, B-tree indexes only (zero ANN indexes).

---

## E. New Staging Database Identity & Revision

- **PostgreSQL Server:** `vectorforge-pgvector-dr-rehearsal` (`7263140c95e3`, `pgvector/pgvector:1.0.0-pg17@sha256:5b07d56d9dff59b4dcfa6bb385f1870c9c4a2f30389bab4444e8d361e0739061`, `127.0.0.1:5437`)
- **Database Name:** `vectorforge_restore_test_stg_20261219a`
- **Dedicated Runtime Role:** `vectorforge_staging_20261219_app` (`LOGIN`, `NOSUPERUSER`, `NOCREATEDB`, `NOCREATEROLE`, `NOREPLICATION`, `NOBYPASSRLS`, `NOINHERIT`, `CONNECTION LIMIT 10`; secret stored outside Git at `<external-backup-root>\staging-20261219\secrets\vectorforge_staging_20261219_app.txt`)
- **Least-Privilege Grants:** `CONNECT` on DB, `USAGE` on schema `public` (also retaining `USAGE` for restored table owner `vectorforge` so PostgreSQL FK referential triggers `FOR KEY SHARE` succeed without exposing `CREATE` to `PUBLIC` or runtime roles), `SELECT` on `alembic_version`, `SELECT/INSERT/UPDATE/DELETE` on `tenants, api_keys, collections, vectors`, and sequence `USAGE/SELECT`.
- **Schema State:** `pgvector 1.0.0`, Alembic `7f3c2a9b41e0`, `vectors.values` UDT `vector`, `vectors.vector_id` collation `C`, `11` B-tree/unique/PK indexes, all check/FK constraints present (`ck_collections_collections_dimension_max <= 16000`, `ck_vectors_vectors_values_non_empty`).
- **Pre-Deploy Restored Counts & Checksums:** `2` tenants, `6` API keys, `3` collections, `5` vectors; `vector_sha256=35e51539ea2b79a1b9ae96d725f08502d1211c51a1d18ed371dc84450ff31c0d`, `metadata_sha256=387b8f7096f8e1196f28ec7914766915d1b18ca8b83dddadfa0349e9cdd03bf5`.
- **Post-Smoke Staging Counts:** `5` tenants (`2` restored + `3` staging smoke test tenants: `stg-tenant-alpha`, `stg-tenant-beta`, `stg-tenant-disabled`), `3` collections, `5` vectors (temporary smoke collection deleted cleanly).

---

## F. Dedicated Staging Redis Container, Network & Namespace

- **Container:** `vectorforge-redis-staging-20261219` (`bbe14ab2a08a`, `redis:7-alpine@sha256:c5d34a98396a4775e223c74e929162c35c5a2182901ba26b50ade939941ce14b`, Redis `7.4.12`)
- **Hardening & Persistence:** `--user 999:1000`, `--read-only`, `--cap-drop=ALL`, `--security-opt no-new-privileges:true`, `--memory 128m`, `--cpus 0.5`, `--pids-limit 64`, `--restart no`; dedicated volume `vectorforge-redis-staging-20261219-data`; `appendonly yes`, `appendfsync everysec`, `maxmemory 96mb`, `maxmemory-policy noeviction`, `requirepass` configured via owner-only mounted config (`redis-staging.conf`).
- **Host Ports:** None (`Ports={"6379/tcp":null}`).
- **Namespace Isolation:** Unauthenticated `PING`/`HELLO` rejected (`AuthenticationError`). Staging API uses DB `0` with prefix `vfstg_20261219` (`total=4` active / `11` peak keys under `vfstg_20261219:preauth`, `vfstg_20261219:rl`, `vfstg_20261219:usage`; `0` foreign keys). Rollback rehearsal API used DB `1` with prefix `vfrollback_20261219` (`total=2` keys; `0` foreign keys).

---

## G. Isolated Network Topology

- **Staging Bridge Network:** `vectorforge-staging-20261219-net` (`172.26.0.0/16`)
- **Members:**
  - `vectorforge-pgvector-dr-rehearsal` (`172.26.0.2`, also on `vectorforge-pgvector-dr-net`)
  - `vectorforge-redis-staging-20261219` (`172.26.0.3`)
  - `vectorforge-api-staging-20261219` (`172.26.0.4`)
- **Excluded Services:** Zero overlap with `vectorforge_default`, `vectorforge-postgres`, `vectorforge-redis`, `vectorforge-api-local-staging`, `vectorforge-deploy-validation-net`, `agentflow_default`, `asciidoc_default`, or Wine containers.

---

## H. Loopback-Only Access Endpoint

- **Staging API Mapping:** `127.0.0.1:8016->8010/tcp`
- **`netstat -ano -p TCP` Verification:** Single loopback listener `TCP 127.0.0.1:8016 0.0.0.0:0 LISTENING 12900`; zero `0.0.0.0` or LAN listeners.
- **Temporary Rollback Rehearsal Slot (Stopped Post-Drill):** Used separate loopback binding `127.0.0.1:8017->8010/tcp`, closed cleanly after container stop.

---

## I. Runtime Security Settings (`vectorforge-api-staging-20261219`)

- `User=10001:10001` (`vectorforge`)
- `ReadOnly=true`, `/tmp` mounted `tmpfs` (`rw,noexec,nosuid,size=64m`)
- `CapDrop=["ALL"]`, `SecurityOpt=["no-new-privileges:true"]`, `--init`
- `Memory=536870912` (`512 MiB`), `NanoCpus=1000000000` (`1` CPU), `PidsLimit=128`, `RestartPolicy=no`
- `VECTORFORGE_ENVIRONMENT=staging`, `VECTORFORGE_DOCS_ENABLED=false`, `VECTORFORGE_ALLOW_LOCAL_REDIS_DEFAULT=false`
- No Docker socket, no host PID namespace, no startup Alembic execution.

---

## J. Authentication & Endpoint Smoke Results (`http://127.0.0.1:8016`)

| Check | Outcome | Observed Detail |
|---|---|---|
| `GET /health` | `PASS` | `200` (`73.88 ms`), `X-Request-ID` returned |
| `GET /health/ready` | `PASS` | `200` (`537.21 ms`), `{"status": "ready", "checks": {"postgres": "ok", "redis": "ok"}}` |
| `/docs`, `/redoc`, `/openapi.json` | `PASS` | `404`, `404`, `404` (disabled in `staging`) |
| `TrustedHostMiddleware` (`Host: evil.example.com`) | `PASS` | `400` rejected |
| Missing / invalid / revoked API key | `PASS` | `401` / `401` / `401` |
| Disabled tenant (`stg-tenant-disabled`) | `PASS` | `403` rejected |
| Valid key (`stg-tenant-alpha`) `POST /collections` | `PASS` | `201` (`128.09 ms`), `X-RateLimit-*` headers returned |
| Cross-tenant access (`stg-tenant-beta` -> alpha collection) | `PASS` | `404` |
| `DELETE /collections/{name}` & verify gone | `PASS` | `204` then `404` |

---

## K. Numeric & Search Contract Validation (`http://127.0.0.1:8016`)

| Check | Outcome | Observed Detail |
|---|---|---|
| Single & batch insert + metadata + `float32` readback | `PASS` | `201` / `200`, values equal `np.float32`, metadata preserved |
| Cosine search (Top-K `k=2`, `batch_size=2`, tie-break) | `PASS` | `200` (`27.52 ms`), returned `['tie_a', 'tie_b']` |
| Euclidean search (Top-K `k=2`, `batch_size=2`, tie-break) | `PASS` | `200` (`21.20 ms`), returned `['tie_a', 'tie_b']` |
| Manhattan search (Top-K `k=2`, `batch_size=2`, tie-break) | `PASS` | `200` (`20.27 ms`), returned `['tie_a', 'tie_b']` |
| Invalid input (`[]`, dim mismatch, `1e-46` underflow, `1e39` overflow, `NaN`) | `PASS` | All returned `422` |
| Zero-vector rules | `PASS` | Cosine zero query `422`; zero candidate insert `201`; cosine w/ zero candidate `422`; Euclidean zero query `200`; Manhattan zero query `200` |

---

## L. Monitoring & Structured Logs

- `GET /metrics` returned `200`, growing from `11,453` bytes before smoke tests to `46,415` bytes after smoke tests with `vectorforge_search_duration_seconds_count` and `vectorforge_http_requests_total` recorded.
- Container logs emitted UTC ISO-8601 JSON lines with `request_id`, route templates, status codes, durations, clean startup/shutdown events, and zero exposed secrets or Alembic startup actions.

---

## M. Staging Pre-Deployment Backup Integrity

- **Archive:** `<external-backup-root>\staging-20261219\vf_pg_20261219T143358Z_42bee8a6.dump` (`14,260` bytes, created before staging key provisioning / write smoke tests)
- **Manifest:** `vf_pg_20261219T143358Z_42bee8a6.manifest.json` (`backup_id=vf_pg_20261219T143358Z_42bee8a6`, `pg_dump (PostgreSQL) 17.12`, `alembic_revision=7f3c2a9b41e0`, `32` TOC entries)
- **SHA-256:** `82ee5317c156229e7eb21e6d83bc5e380f4205afe142373a3c23180b86cb5d3c` (verified `EXIT=0`)

---

## N. Rollback Compatibility Audit (Strategy Selection)

- Inspected stopped `vectorforge-api-local-staging` (`e1925cf8b3d2`) and immutable image `vectorforge-api:local-staging` (`sha256:e228ac1b53a574bb1289e7f7b17a2699d9f99bd0d0e5e83b2e23052e986ab10e`), as well as `vectorforge-api:recovery-hardening-15-6-12` (`sha256:c136fa10198f04fa819221608ca81ff0bfe435137af8f395b0069253f082fc3f`):
  - Older images contain ONLY Alembic revisions up to `04e499ce2ac0`, lack `pgvector` Python package (`pgvector installed: None`), lack `app/core/numeric_contract.py`, and map `VectorRecord.values` to `ARRAY(DOUBLE_PRECISION)`.
- **Selected Strategy: Strategy B — Coordinated Application + Database Rollback.** An older application container cannot run directly against a `7f3c2a9b41e0` `pgvector` database and must be paired with a legacy `04e499ce2ac0` database restore.

---

## O. Pre-Deployment Pgvector Database Restore Rehearsal (`Phase 9`)

- **Target Database:** `vectorforge_restore_test_stgrollback_20261219a` (fresh empty database restored from `vf_pg_20261219T143358Z_42bee8a6.dump` using `verify_postgres_backup.py --restore` without `--clean`/`--create`).
- **Verification:** `RESTORE_EXIT=0`, `pgvector 1.0.0`, Alembic `7f3c2a9b41e0`, `vectors.values` UDT `vector`, `vectors.vector_id` collation `C`, counts `(2, 6, 3, 5)`, `11` indexes, `vec_sha256` & `meta_sha256` exact match (`True`/`True`), and `vectorforge_staging_20261219_app` least-privilege queries succeeded.

---

## P. Coordinated Application Rollback & Recovery Rehearsal (`Phase 10`, Strategy B)

1. Stopped RC1 container `vectorforge-api-staging-20261219` cleanly in `0.61s` (`ExitCode=143`, `OOMKilled=false`, `Application shutdown complete`).
2. Restored preserved pre-migration legacy float64 archive `vf_pg_20261218T193436Z_25f7bb6a.dump` (`fbc71e88f641e739615063e4b5cd469984eafa3eb771f11a8a376c730ba3f034`, `30` TOC entries) into `vectorforge_restore_test_stglegacy_20261219` -> verified Alembic `04e499ce2ac0`, `vectors.values` type `ARRAY (_float8)`, counts `(2, 6, 3, 5)`.
3. Started older image `vectorforge-api:local-staging` (`sha256:e228ac1b53a574bb1289e7f7b17a2699d9f99bd0d0e5e83b2e23052e986ab10e`) in isolated container `vectorforge-api-rollback-rehearsal-20261219` on `127.0.0.1:8017` against `vectorforge_restore_test_stglegacy_20261219` and staging Redis DB `1` (`vfrollback_20261219`).
4. Verified rollback API on `127.0.0.1:8017`: `/health` (`200`), `/health/ready` (`200`), `GET /collections` (`200`, `['demo-documents', 'tenant-a-private']`), and `POST /collections/demo-documents/search` (`200`, `returned: 2`, `top_id: doc-003`).
5. Stopped `vectorforge-api-rollback-rehearsal-20261219` cleanly (`ExitCode=143`, `OOMKilled=false`; port `8017` closed).
6. Verified `vectorforge_restore_test_stg_20261219a` remained intact at `7f3c2a9b41e0`, restarted `vectorforge-api-staging-20261219` (`healthy` in `7.00s`, `Restarts=0`), and verified `http://127.0.0.1:8016/health/ready` (`200`) and authenticated `GET /collections` (`200`).

---

## Q. Resource & Latency Measurements

| Metric | Observed Measurement |
|---|---|
| RC1 Staging API Idle -> Active Memory | `76.42 MiB` -> `84.83 MiB` (post-recovery `84.04 MiB`) / `512 MiB` (`7` PIDs) |
| Staging PostgreSQL (`vectorforge-pgvector-dr-rehearsal`) | `230.9 MiB` -> `236.1 MiB` / `512 MiB` (`7` PIDs) |
| Staging Redis (`vectorforge-redis-staging-20261219`) | `4.52 MiB` -> `4.80 MiB` / `128 MiB` (`6` PIDs) |
| Total Active Staging Stack Memory | `~324.9 MiB` (within `3.782 GiB` Docker VM / `7.91 GiB` host RAM) |
| RC1 Startup -> `healthy` / Graceful Stop / Restart | `~36–45s` initial (`15s` start_period + `30s` health interval) / `0.61s` SIGTERM / `7.00s` restart |
| API Smoke Euclidean Search Latency (`n=15`) | `min=18.23 ms`, `p50=18.97 ms`, `p95=20.98 ms`, `max=20.98 ms` |
| DB-Direct `pgvector` Cosine Query Latency (`n=10`) | `min=0.95 ms`, `p50=1.10 ms`, `max=4.45 ms` |

---

## R. Original Infrastructure Preservation Evidence

- `vectorforge-postgres` (`fb9485aad1bc`, `127.0.0.1:5435`): `Status=running`, `Exit=0`, `Restarts=0`.
- `vectorforge-redis` (`63c1c405c2f2`, `127.0.0.1:6380`): `Status=running`, `Exit=0`, `Restarts=0`, keyspace `{'db0': 911, 'db2': 5}` preserved.
- `vectorforge-api-local-staging` (`e1925cf8b3d2`): `Status=exited`, `Exit=255`, `Restarts=0`, `Ports={}` (untouched).
- `vectorforge-redis-integration` (`127.0.0.1:6381`): DB `0` / DB `1` remain `0` / `0` keys.

---

## S. Final Container States

| Container | Final State | Endpoint / Ports |
|---|---|---|
| `vectorforge-api-staging-20261219` | `running` (`healthy`, `Restarts=0`) | `127.0.0.1:8016->8010/tcp` |
| `vectorforge-redis-staging-20261219` | `running` (`Restarts=0`) | Internal only (`6379/tcp`) |
| `vectorforge-pgvector-dr-rehearsal` | `running` (`healthy`, `Restarts=0`) | `127.0.0.1:5437->5432/tcp` + `vectorforge-staging-20261219-net` |
| `vectorforge-api-rollback-rehearsal-20261219` | `exited` (`Exit=143`) | None (`Ports={}`) |
| `vectorforge-api-deploy-validation` | `exited` (`Exit=143`) | None (`Ports={}`) |
| `vectorforge-api-local-staging` | `exited` (`Exit=255`) | None (`Ports={}`) |

---

## T. Remaining Risks & Recommended Next Milestone

1. **Schema-coupled rollback:** Because `7f3c2a9b41e0` converts `ARRAY(DOUBLE_PRECISION)` to `pgvector` `vector` (float32), any production rollback to pre-pgvector images requires **Strategy B** (coordinated database restore from the pre-migration float64 archive — downgrade in place loses float64 precision).
2. **External host / TLS cutover still pending:** Loopback staging uses plain HTTP on `127.0.0.1:8016` and non-TLS bridge links to local PG/Redis. External staging/production cutover must provision TLS PostgreSQL (`sslmode=require`), TLS Redis (`rediss://`), Caddy reverse proxy (`docker-compose.production.yml` + `docker/Caddyfile`), and DNS/ACME.
3. **Recommended next milestone:** **Step 15.6.23 — Cutover Execution Plan / Production Staging Promotion & Benchmark Verification under Hardened API (`127.0.0.1:8016` Load/Latency & Caddy TLS Rehearsal)**, or external staging environment promotion.
