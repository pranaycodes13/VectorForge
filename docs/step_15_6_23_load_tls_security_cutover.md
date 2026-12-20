# Step 15.6.23 — Controlled Load Verification, Caddy TLS Rehearsal & Production Cutover Plan

**Date:** 2026-12-19  
**Milestone:** VectorForge Step 15.6.23 (Bounded Read-Only Load Verification, Isolated Caddy Local TLS Rehearsal, RC1 Security Scan Attempt, and Production Cutover / Rollback Plan)  
**Target Release Candidate:** `vectorforge-api:15.6.21-rc1` (`sha256:4201f679e74f18c41abe1e70c187b25fac8a8fee7a3c4283fa7b730f5b2f8be5`)  
**Local Staging Slot:** `http://127.0.0.1:8016` (`vectorforge-api-staging-20261219`, `healthy`)

---

## A. Overall Verdict

**VERDICT: `PASS WITH GAPS`**

Bounded read-only staging load tests (Phases A/B/C across `95` timed requests + smoke checks, `0` errors, `0` `429`s, `0` resource aborts), isolated local Caddy HTTPS reverse-proxy TLS rehearsal (`TLSv1.3`, SAN `localhost`, explicit CA verification, untouched Windows trust store, verified proxy-only isolation from PostgreSQL/Redis), and production Compose/TLS/cutover/rollback reviews all succeeded.

The verdict is **`PASS WITH GAPS`** (rather than `PASS`) for two explicit pre-production reasons per the milestone acceptance rules:
1. **RC1 vulnerability scan incomplete:** `trivy` is not installed locally, and `docker scout` (`v1.24.0`) stalled at `...Storing image for indexing` after `45s` and was cancelled safely.
2. **External managed PostgreSQL/Redis TLS handshake not tested live:** No TLS-enabled PostgreSQL (`sslmode=verify-full`) or TLS Redis (`rediss://`) server exists in the local workstation environment.

*(No public deployment, DNS change, or public ACME certificate issuance occurred.)*

---

## B. Infrastructure Identities Verified at Preflight

| Component | Identifier / Details | State |
|---|---|---|
| Staging API | `vectorforge-api-staging-20261219` (`c1383b929936`, `vectorforge-api:15.6.21-rc1` `sha256:4201f679...`, `127.0.0.1:8016->8010/tcp`, UID/GID `10001:10001`, `read_only=true`, `cap_drop=ALL`, `512 MiB` / `1` CPU / `128` PIDs) | `running` (`healthy`, `Restarts=0`) |
| Staging Database | `vectorforge_restore_test_stg_20261219a` on `vectorforge-pgvector-dr-rehearsal` (`7263140c95e3`, `pgvector/pgvector:1.0.0-pg17`, `127.0.0.1:5437`, Alembic `7f3c2a9b41e0`, `pgvector 1.0.0`) | `running` (`healthy`, `Restarts=0`) |
| Staging Redis | `vectorforge-redis-staging-20261219` (`bbe14ab2a08a`, `redis:7-alpine`, `128 MiB`, internal only) | `running` (`Restarts=0`) |
| Staging Network | `vectorforge-staging-20261219-net` | `bridge` |
| Untouched Original Postgres | `vectorforge-postgres` (`fb9485aad1bc`, `127.0.0.1:5435`) | `running` (`healthy`, `Restarts=0`) |
| Untouched Original Redis | `vectorforge-redis` (`63c1c405c2f2`, `127.0.0.1:6380`) | `running` (`healthy`, `Restarts=0`) |
| Untouched Original Staging API | `vectorforge-api-local-staging` (`e1925cf8b3d2`, `vectorforge-api:local-staging`) | `exited` (`Exit=255`, `Restarts=0`) |
| Previous Rollback Container | `vectorforge-api-rollback-rehearsal-20261219` (`9b4c35d738ce`) | `exited` (`Exit=143`) |

---

## C. Preflight Memory, Disk & Tooling State

- **Host Windows 10 RAM:** `8,297,572 KB` (~`7.91 GiB`) total; `1,195,124 KB` (`~1,167 MiB`, and `1,274.46 MiB` right before Phase A) free physical memory (above the `700 MiB` abort floor).
- **Docker Desktop Linux VM (`linux/amd64`):** `MemTotal=3,965,492 kB` (`3,872.55 MiB` / `3.782 GiB`, `4` vCPUs); `MemAvailable=2,640,348 kB` (`2,578.46 MiB`).
- **Disk `C:`:** `212.61 GiB` used, `24.49 GiB` free.
- **Load & Scan Tooling:** `k6` and `trivy` not installed; `httpx==0.29.0` present in `.venv`; `curl.exe` at `C:\Windows\system32\curl.exe`; `docker scout` CLI `v1.24.0`.
- **Pre-Test Integrity:** Staging DB `vec_sha256` and `meta_sha256` matched `pre_deploy_integrity.json` (`True`/`True`), and `vf_pg_20261219T143358Z_42bee8a6.dump` SHA-256 `82ee5317...` confirmed intact.

---

## D. Load-Testing Workload Details (`Phase 1` & `Phase 2`)

- **Tooling:** Custom `asyncio` + `httpx.AsyncClient` harness saved outside the repository at `<external-backup-root>\step_15_6_23\load_harness.py` (no auth headers or API keys logged).
- **Target Dataset:** Existing staging tenant `local-development`, collection `demo-documents` (`dimension=3`, `3` stored vectors), using deterministic query vector fetched from `doc-002` via authenticated `GET`.
- **Dataset Limitation:** This staging dataset holds `3` vectors (`5` total vectors across `3` collections); **these results verify runtime stability and low-load HTTP/DB/Redis behavior, NOT full-scale production throughput** (for larger-corpus latency see Step 15.6.16B's `22,008`-vector pgvector dataset).
- **Authentication Hygiene:** Created temporary read-only test key `step23-load-test-key` (`public_id=51840608400d5c0332a6dae9e1ee7576`) for `local-development`, used only during testing, and revoked afterward (`is_revoked=True`).
- **Workload:** Read-only `POST /collections/demo-documents/search` (`cosine`, `k=3`) across 3 timed phases (120s total timed load, max `4` VUs, think times chosen to stay cleanly within the `30`-token / `0.5/s` per-key search bucket) plus pre-load `cosine`, `euclidean`, and `manhattan` correctness checks.

---

## E. Load-Test Results & Latency Percentiles

- **Pre-Load Metric Correctness:** `cosine`, `euclidean`, and `manhattan` each returned `200` with exact ordering `['doc-002', 'doc-004', 'doc-003']`.

| Phase | Concurrency | Duration (s) | Pause (s) | Total Req | RPS | 2xx | 429 | 5xx | Trans Err | min (ms) | p50 (ms) | p95 (ms) | p99 (ms) | max (ms) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `Phase_A_Baseline` | `1` | `30.00` | `2.1` | `15` | `0.500` | `15` | `0` | `0` | `0` | `22.99` | `25.09` | `30.71` | `30.71` | `30.71` |
| `Phase_B_Light` | `2` | `45.01` | `2.5` | `36` | `0.800` | `36` | `0` | `0` | `0` | `20.28` | `23.50` | `31.23` | `146.65` | `146.65` |
| `Phase_C_Moderate` | `4` | `45.00` | `4.2` | `44` | `0.978` | `44` | `0` | `0` | `0` | `22.52` | `52.04` | `148.40` | `185.28` | `185.28` |

---

## F. Resource Usage by Phase

| Snapshot | API Mem / PIDs | PG Mem / PIDs | Redis Mem / PIDs | Caddy Mem / PIDs | Host Free (MiB) | VM Avail (MiB) | Abort Triggers |
|---|---|---|---:|---:|---:|---:|---|
| Pre-load | `84.82 MiB` (`16.57%`) / `7` | `235.9 MiB` (`46.07%`) / `7` | `4.312 MiB` (`3.37%`) / `6` | — | `1,274.46` | `2,579.63` | None |
| After Phase A (`1` VU) | `85.39 MiB` (`16.68%`) / `7` | `236.1 MiB` (`46.12%`) / `7` | `4.578 MiB` (`3.58%`) / `6` | — | `1,259.59` | `2,580.38` | None |
| After Phase B (`2` VUs) | `85.07 MiB` (`16.62%`) / `7` | `235.9 MiB` (`46.08%`) / `7` | `4.621 MiB` (`3.61%`) / `6` | — | `1,334.91` | `2,577.13` | None |
| After Phase C (`4` VUs) | `85.58 MiB` (`16.72%`) / `9` | `240.8 MiB` (`47.03%`) / `9` | `4.652 MiB` (`3.63%`) / `6` | — | `1,268.96` | `2,576.12` | None |
| Caddy TLS Rehearsal | `87.42 MiB` (`17.07%`) / `7` | — | — | `15.11 MiB` (`11.81%`) / `7` | — | — | None |

---

## G. Staging Health Before & After Testing

- **Before:** `/health` `200`, `/health/ready` `200` (`postgres: ok`, `redis: ok`), `Restarts=0`.
- **After Load:** `/health` `200`, `/health/ready` `200`, `Restarts=0`.
- **After Caddy TLS Rehearsal & Key Revocation:** `vectorforge-api-staging-20261219` remained `running` (`healthy`, `Restarts=0`), `http://127.0.0.1:8016/health` `200`, DB counts `(5, 3, 5)` with `vec_match=True` & `meta_match=True`, Redis DB `0` containing only `6` `vfstg_20261219:usage:*` keys (`0` foreign keys).

---

## H. Caddy Version & Image Identity

- **Container:** `vectorforge-caddy-tls-rehearsal-20261219` (`0f641603cb8f`)
- **Pinned Image:** `caddy:2.11.7-alpine@sha256:e70b164da81ef698b3ad19af799ea6086ce6d9e48ed4079eb9fe26f6fbf14ee5` (`--pull=never`, `93.1 MB`)
- **Runtime Flags:** `--read-only`, `--tmpfs /tmp:rw,noexec,nosuid,size=16m`, `--cap-drop=ALL`, `--cap-add=NET_BIND_SERVICE` *(required because `/usr/bin/caddy` carries `cap_net_bind_service` file capabilities; with `no-new-privileges:true`, dropping `CAP_NET_BIND_SERVICE` yields `exec /usr/bin/caddy: operation not permitted`)*, `--security-opt no-new-privileges:true`, `--memory 128m`, `--cpus 0.5`, `--pids-limit 64`, `--restart no`.
- **Final State:** Stopped cleanly (`exited`, `Exit=0`) after rehearsal while preserving `vectorforge-caddy-tls-rehearsal-data` and `vectorforge-caddy-tls-rehearsal-config` volumes.

---

## I. Local HTTPS Configuration

- External validation Caddyfile: `<external-backup-root>\step_15_6_23\Caddyfile.validation` (`caddy validate`: `Valid configuration`).
- Global options: `admin off`, `skip_install_trust`.
- Site block: `https://localhost:8443` with `tls internal`, `reverse_proxy vectorforge-api-upstream:8010 { header_up Host localhost }`, and security headers (`X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, `Permissions-Policy: camera=(), microphone=(), geolocation=()`).
- Published port: `127.0.0.1:8443->8443/tcp` (`netstat`: `TCP 127.0.0.1:8443 0.0.0.0:0 LISTENING 12900` only during test; zero ports `80`/`443` or LAN bindings).

---

## J. TLS Certificate Validation

- **Untrusted Client Failure:** `httpx.Client(verify=True)` without explicit CA failed with `ConnectError` (certificate verify failed).
- **Explicit OpenSSL / Python TLS Validation (`caddy-local-root.crt` exported public root ONLY; private CA key never exported):**
  - Negotiated `TLSv1.3` (`TLS_AES_128_GCM_SHA256`), `SAN: (('DNS', 'localhost'),)`, `notBefore: Dec 19 15:19:06 2026 GMT`, `notAfter: Dec 20 03:19:06 2026 GMT` (from both Windows Python `httpx`/`ssl` and an ephemeral Linux OpenSSL container on `vectorforge-staging-proxy-20261219-net`).
  - Windows `curl.exe` uses native Schannel rather than OpenSSL and rejected the non-system-trusted local Caddy PKI handshake (`curl: (35) schannel: failed to receive handshake, SSL/TLS connection failed`) with and without `--ssl-no-revoke` because the Windows trust store was intentionally kept untouched.
- **Proxied Functional Checks (`https://localhost:8443`):** `/health` -> `200` (with all 4 Caddy security headers), `/health/ready` -> `200`, authenticated `POST /collections/demo-documents/search` -> `200` (`top_id: doc-002`, `X-Request-ID: 11111111-2222-4333-8444-555555555555` preserved).
- **Direct API Parity & Host Check (`http://127.0.0.1:8016`):** Continued serving `200` on `/health` and returned `400` for `Host: evil.example.com`.
- **Zero Public ACME/DNS Calls:** Caddy logs confirmed `issuer=local` (`obtaining certificate identifier=localhost`) and `root certificate trust store installation disabled`.

---

## K. Local CA Trust-Store Preservation

| Windows Root Store | Count Before | SHA-256 Thumbprint Digest Before | Count After | Match After |
|---|---:|---|---:|---|
| `Cert:\CurrentUser\Root` | `50` | `36518B4A4AD0F99017ADEC260545F94283636221DC85C4D2CCE25538DA6CF8C1` | `50` | **`True`** |
| `Cert:\LocalMachine\Root` | `50` | `36518B4A4AD0F99017ADEC260545F94283636221DC85C4D2CCE25538DA6CF8C1` | `50` | **`True`** |

---

## L. Proxy-Only Network Isolation

- **Network:** `vectorforge-staging-proxy-20261219-net` (`172.27.0.0/16`), attached ONLY to `vectorforge-api-staging-20261219` (alias `vectorforge-api-upstream`, `172.27.0.2`) and `vectorforge-caddy-tls-rehearsal-20261219` (`172.27.0.3`).
- **TCP/DNS Reachability Probe from `vectorforge-staging-proxy-20261219-net`:**
  - `vectorforge-api-upstream:8010` -> `REACHABLE (172.27.0.2)`
  - `vectorforge-pgvector-dr-rehearsal:5432` -> `BLOCKED/UNREACHABLE (gaierror: [Errno -2] Name or service not known)`
  - `vectorforge-redis-staging-20261219:6379` -> `BLOCKED/UNREACHABLE (gaierror: [Errno -2] Name or service not known)`

---

## M & N. RC1 Image Vulnerability Scan & Severity Assessment

- **Target:** `vectorforge-api:15.6.21-rc1` (`sha256:4201f679e74f18c41abe1e70c187b25fac8a8fee7a3c4283fa7b730f5b2f8be5`).
- **Scanner Availability & Result:** `trivy` is not installed locally. `docker scout cves local://vectorforge-api:15.6.21-rc1 --output <external-backup-root>\step_15_6_23\rc1_scout_cves.txt` (`docker scout` CLI `v1.24.0`) stalled at `...Storing image for indexing` for `45s` and was cancelled safely without retrying.
- **Vulnerability DB Timestamp / CVE Counts:** **Unavailable / incomplete** (`scanner_metadata.json` recorded).
- **Release Gate Impact:** Public deployment remains **blocked (`PASS WITH GAPS`)** until a full Trivy/Scout scan completes with zero unmitigated `CRITICAL`/`HIGH` CVEs.

---

## O. Production Compose & Caddy Static Review

Reviewed [docker-compose.production.yml](../docker-compose.production.yml), [docker/Caddyfile](../docker/Caddyfile), and [.env.production.example](../.env.production.example) read-only:

- **Verified Controls:** No PG/Redis containers or ports defined (external managed endpoints), `api` uses `expose: ["8010"]` (no host port), `read_only: true`, `init: true`, `cap_drop: [ALL]`, `no-new-privileges:true`, `VECTORFORGE_DOCS_ENABLED=false`, `VECTORFORGE_ALLOW_LOCAL_REDIS_DEFAULT=false`, `FORWARDED_ALLOW_IPS=${VECTORFORGE_TRUSTED_PROXY_CIDRS:?...}`, `caddy` pinned by digest (`caddy:2.11.7-alpine@sha256:e70b164d...`), `caddy` blocks `/metrics` & `/metrics/*` (`404`) before `reverse_proxy api:8010`, strips `Server`, and sets HSTS/nosniff/DENY/no-referrer headers.
- **Missing / Placeholder Items Requiring Target-Host Provisioning:**
  1. Actual `DOMAIN`, `ACME_EMAIL`, `DATABASE_URL`, `VECTORFORGE_REDIS_URL`, `VECTORFORGE_ALLOWED_HOSTS`, `VECTORFORGE_TRUSTED_PROXY_CIDRS`, and `VECTORFORGE_PREAUTH_IP_HASH_SECRET` (`.env.production` does not exist in workspace; `.env.production.example` contains placeholders).
  2. `docker-compose.production.yml` omits `mem_limit`, `cpus`, and `pids_limit` on `api` and `caddy` (operators must add target host bounds, e.g., `512m` / `1.0` / `128` on constrained hosts).
  3. Secrets are passed via environment variables rather than Docker `_FILE` secrets, and no TLS CA certificate bind mounts exist for `sslrootcert` / `ssl_ca_certs`.

---

## P. Production PostgreSQL & Redis TLS Readiness

Verified from [backend/app/database/session.py](../backend/app/database/session.py), [backend/app/core/redis.py](../backend/app/core/redis.py), and in-container OpenSSL CA paths inside `vectorforge-api:15.6.21-rc1`:

- **System CA Store in RC1 Image:** `/etc/ssl/certs/ca-certificates.crt` and `/usr/lib/ssl/cert.pem` exist (`True`).
- **PostgreSQL TLS:** `create_db_engine` passes `DATABASE_URL` (`postgresql+psycopg://...`) directly to Psycopg 3 (`libpq`), which supports `sslmode=verify-full` and `sslrootcert=/run/certs/postgres-ca.crt` URL parameters. **Gap:** `.env.production.example` defaults to `sslmode=require` (no hostname/CA verification); target `.env.production` must upgrade to `sslmode=verify-full` (plus `sslrootcert` if private CA) and mount the CA cert read-only.
- **Redis TLS & Auth/ACL:** `_validate_redis_url` allows `rediss://`, and `redis.asyncio.from_url` (`redis==8.2.0`) supports `rediss://user:password@host:port/db?ssl_cert_reqs=required&ssl_ca_certs=/run/certs/redis-ca.crt` (defaulting to hostname verification + system CA store when `rediss://` is used). **Gap:** Application code permits plaintext `redis://` even when `VECTORFORGE_ENVIRONMENT=production`; operational deployment validation must verify `rediss://` is set.
- **Lifecycle Controls Required on Production Host:** Mount CA certificates read-only (`:ro`), alert on certificate expiry >= 30 days ahead, rotate DB/Redis/HMAC secrets via out-of-band orchestration + graceful rolling container restart, and alert on `StorageError` / `RateLimiterUnavailableError` / `/health/ready` `503` failures caused by expired/invalid TLS certs.

---

## Q. Production Cutover Procedure (Runbook)

### Stage 1 — Before Cutover
1. Verify release image immutable digest (`vectorforge-api@sha256:...`), and complete a **clean Trivy/Scout CVE scan** with zero unaccepted `CRITICAL`/`HIGH` findings.
2. Confirm external managed PostgreSQL 17.12 (`pgvector 1.0.0`) with `sslmode=verify-full` CA cert, and external managed Redis 7 (`rediss://` + ACL/password) CA cert.
3. Provision `.env.production` outside Git (populated from [.env.production.example](../.env.production.example)) with confirmed `DOMAIN`, `ACME_EMAIL`, `VECTORFORGE_ALLOWED_HOSTS`, confirmed Caddy ingress CIDR for `VECTORFORGE_TRUSTED_PROXY_CIDRS` / `FORWARDED_ALLOW_IPS`, `VECTORFORGE_DOCS_ENABLED=false`, `VECTORFORGE_ALLOW_LOCAL_REDIS_DEFAULT=false`, and fresh `>= 32`-byte `VECTORFORGE_PREAUTH_IP_HASH_SECRET`.
4. Provision least-privilege DB role (`NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT`; grant `USAGE ON SCHEMA public` to both table owner and runtime role, `SELECT` on `alembic_version`, CRUD on app tables, `USAGE/SELECT` on sequences).
5. Take a verified custom-format pre-cutover backup (`scripts.backup_postgres` + `scripts.verify_postgres_backup --restore`) and verify sufficient host CPU/RAM/disk headroom. Freeze unrelated schema changes.

### Stage 2 — Deployment
1. Run explicit migration job (`alembic upgrade head` -> `7f3c2a9b41e0`) and confirm `pg_extension` `vector` `1.0.0`, `vector` column type, and `COLLATE "C"` on `vector_id`.
2. Validate Compose (`docker compose --env-file .env.production -f docker-compose.production.yml config --quiet`) and start internal-only stack (`docker compose ... up -d`).
3. Verify container health (`GET /health` `200`, `GET /health/ready` `200`), disabled docs (`/docs`, `/redoc`, `/openapi.json` -> `404`), Caddy TLS + security headers + external `/metrics` -> `404` block, authenticated smoke tests across `cosine`, `euclidean`, `manhattan`, cross-tenant `404`, and `float32` precision.

### Stage 3 — Traffic Switch
1. Update DNS (`A`/`AAAA`) or load-balancer target to the Caddy ingress (`80`/`443` open; `8010`, `5432`, `6379`/`6380` blocked at firewall), accounting for DNS TTL propagation.
2. Confirm ACME certificate issuance/renewal into `caddy_data` volume and test HTTPS externally (`curl -sS https://$DOMAIN/health`).
3. **Halt criterion:** Any `5xx` > `1%`, `/health/ready` `503`, failed TLS/auth, or DB/Redis error -> immediately revert LB/DNS and execute **Stage R (Rollback)** below.

### Stage 4 — Post-Cutover Validation
Verify `/health`, `/health/ready`, auth (`401`/`403`/`404`), CRUD + `float32` + all 3 search metrics, DB pool gauges, Redis rate-limit/usage keys, Prometheus alerts, structured JSON logs with `X-Request-ID`, and schedule first post-cutover backup.

---

## R. Coordinated Rollback Procedure (Strategy B)

Because `vectorforge-api:local-staging` (`04e499ce2ac0`, `ARRAY(DOUBLE_PRECISION)`) is **incompatible** with migrated `7f3c2a9b41e0` (`pgvector` `vector`), never attach an older image to a migrated DB:

1. Drain/stop ingress traffic to the new release API (`vectorforge-api`).
2. **Preserve the failed `7f3c2a9b41e0` database intact** for forensic analysis and write recovery.
3. Restore the last verified pre-migration `04e499ce2ac0` float64 backup archive into a fresh rollback database/instance (never in-place downgrade if original float64 precision is required).
4. Verify `04e499ce2ac0` revision, `ARRAY(_float8)` column type, row counts, and checksums.
5. Start `vectorforge-api:local-staging` (`sha256:e228ac1b...`) pointed strictly at the restored `04e499ce2ac0` database and isolated/dedicated Redis keyspace.
6. Verify `/health`, `/health/ready`, and authenticated read/search requests before restoring external traffic.
7. **Post-cutover writes & RPO/RTO:** RPO, RTO, and backup retention windows are **owner operational decisions** not yet set by policy. Any writes committed after the `04e499ce2ac0` backup timestamp must be extracted from the preserved `7f3c2a9b41e0` database and replayed cleanly via idempotent API writes after service stabilization (evaluating forward-fix vs rollback first if write volume makes replay costlier than patching forward).

---

## S. 8 GiB Workstation Limitations & Capacity Guidance

- Host RAM `7.91 GiB` (`~1.2 GiB` free before load), Docker VM `3.782 GiB` (`~2.52 GiB` available, shared with unrelated `wine_*`, `agentflow-*`, `asciidoc_pgvector`, and untouched `vectorforge-postgres`/`vectorforge-redis` totaling `~414 MiB`).
- **Observed VectorForge Active Staging Stack:** API (`85.58`–`87.42 MiB`) + PG17 pgvector (`240.8 MiB`) + Redis (`4.65 MiB`) + Caddy (`15.11 MiB`) = **`~348 MiB`** active (`< 1.3 GiB` combined hard limits).
- **Operational Guidance:** This `8 GiB` host safely runs the single-worker hardened staging stack + bounded tests (`<= 4` VUs) sequentially, **must NOT run concurrent multi-image `--no-cache` builds or heavy vulnerability scans alongside active load**, and **must use a larger staging host (>= 16 GiB RAM) for high-concurrency or `22k+`-vector sustained load tests**.

---

## T. Outstanding Risks & Artifacts

1. **Image vulnerability scan (`PASS WITH GAPS`):** Run full `trivy image` / `docker scout cves` in CI or a larger host before any external promotion.
2. **External TLS handshake (`PASS WITH GAPS`):** Verify live `sslmode=verify-full` PostgreSQL and `rediss://` Redis handshakes against actual managed endpoints during target-host cutover.
3. **External Step 15.6.23 Artifacts (`<external-backup-root>\step_15_6_23\`):** `load_harness.py`, `load_results.json`, `load_results.csv`, `Caddyfile.validation`, `caddy-local-root.crt` (public cert only), `scanner_metadata.json`, `win_root_before.txt`, and revoked `load_test_key.json`.

---

## U. Exact Next Milestone

**Step 15.6.24 — CI/External Host Image Vulnerability Scan (`Trivy`/`Scout`) & Managed PostgreSQL/Redis TLS Verification (`sslmode=verify-full` / `rediss://`)** prior to external cutover.
