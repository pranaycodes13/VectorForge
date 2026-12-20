# VectorForge — Step 15.6.27: Managed PostgreSQL/Redis TLS Verification, RC3 Staging Readiness & Production Release Sign-off

**Date:** 2026-12-21  
**Milestone:** Step 15.6.27  
**Release Candidate:** `vectorforge-api:15.6.26-rc3` (`sha256:38f558affd1a3fb041aa3a6f99496eebfae446d02adb1133f6555cf022c41dfb`)  
**Step Verdict:** `PASS WITH GAPS`  
**Public Promotion Decision:** `HOLD` (Not authorized for public deployment)

---

## 1. Executive Summary

Step 15.6.27 evaluated managed PostgreSQL/Redis TLS configuration readiness, completed the per-CVE owner risk-acceptance packet for all `15` residual Debian Trixie HIGH CVEs (`51` binary package findings), verified production Compose secret-file and CA mount configuration directly against `vectorforge-api:15.6.26-rc3`, confirmed preservation of RC1, RC2, RC3, and original infrastructure, and compiled the production release gate matrix, cutover checklist, Strategy B rollback plan, and missing owner inputs list.

No managed PostgreSQL/Redis endpoints or CA bundles exist yet, and owner risk acceptance for the `15` residual HIGH CVEs remains `PENDING`; consequently, live managed TLS checks are `NOT AVAILABLE` and public production promotion remains **`HOLD`**.

---

## 2. Infrastructure Preflight & Preservation State

- **Git / Host:** Branch `master`; `Docker 29.7.2`, `Docker Compose v5.4.0`; host `7.91 GB` RAM (`954.1 MB` free), Docker VM `3,965,496 kB` total (`2,948,544 kB` available), `C:` `22.02 GiB` free.
- **Immutable Image Identities Verified:**
  - RC1 (`vectorforge-api:15.6.21-rc1`): `sha256:4201f679e74f18c41abe1e70c187b25fac8a8fee7a3c4283fa7b730f5b2f8be5` (`89,537,375` bytes)
  - RC2 (`vectorforge-api:15.6.25-rc2`): `sha256:a1c5fbb661a064c7b7c51f374e1bb846298467842a3bf2268c55e7cc881dacbc` (`94,145,607` bytes)
  - RC3 (`vectorforge-api:15.6.26-rc3`): `sha256:38f558affd1a3fb041aa3a6f99496eebfae446d02adb1133f6555cf022c41dfb` (`86,241,535` bytes)
- **Container & Service Observations:**
  - `vectorforge-postgres` (`127.0.0.1:5435`) and `vectorforge-redis` (`127.0.0.1:6380`) are `Up (healthy)` (`accepting connections`, `PONG`).
  - `vectorforge-api-local-staging` remains `Exited (255)` untouched.
  - Following the recent host/Docker restart (~36 minutes prior to preflight), `vectorforge-api-staging-20261219` (`127.0.0.1:8016`), `vectorforge-redis-staging-20261219`, `vectorforge-pgvector-dr-rehearsal` (`127.0.0.1:5437`), `vectorforge-redis-integration` (`127.0.0.1:6381`), and `vectorforge-redis-rc3-20261219` were in `Exited (255)` state, and `vectorforge-api-rc3-validation` (`127.0.0.1:8019`) was `Exited (143)` from Step 15.6.26; per safety rules, none were auto-started, replaced, or modified (`127.0.0.1:8016` and `127.0.0.1:8019` had no active TCP listener during preflight).
- **Backup & Scan Artifacts Intact:** All `14` Step 15.6.26 RC3 scan/SBOM files and prior backup directories under `<external-backup-root>\` remain intact.

---

## 3. Residual HIGH CVE Risk-Acceptance Review

All `15` unique HIGH CVEs across `51` binary package findings in `vectorforge-api:15.6.26-rc3` were reviewed from `<external-backup-root>\step_15_6_26\scan\rc3_residual_risk_register.json` and `rc3_vulnerability_report.json` and documented in:

- [docs/rc3_residual_cve_owner_risk_acceptance.md](./rc3_residual_cve_owner_risk_acceptance.md)
- `<external-backup-root>\step_15_6_27\owner_risk_acceptance_template.md`

Every CVE decision is initialized to **`PENDING`** (with CVSS v3.1/v4.0 scores, CWEs, reachability, Debian Trixie status, compensating controls, `2027-01-20` review target, and patch-trigger condition). No owner approval was fabricated.

---

## 4. Managed Endpoint Discovery & TLS Verification Status

Inspection of environment variables, `.env*` files, and external backup/secret directories confirmed that no `.env.production` or managed PostgreSQL/Redis endpoint files exist.

| Required Input | PostgreSQL | Redis |
|---|---|---|
| Managed hostname | Missing | Missing |
| Port | Missing | Missing |
| CA file | Missing | Missing |
| Authentication file | Missing | Missing |
| Hostname verification | Missing (configured in template as `sslmode=verify-full`) | Missing (configured in template as `rediss://` + `ssl_cert_reqs=required`) |
| Authorized network access | Unknown | Unknown |

- **Managed PostgreSQL TLS Verification:** **`NOT AVAILABLE`** (`<external-backup-root>\step_15_6_27\postgres_tls_verification.json`).
- **Managed Redis TLS Verification:** **`NOT AVAILABLE`** (`<external-backup-root>\step_15_6_27\redis_tls_verification.json`).
- **RC3 Application-Level Managed TLS Check:** **`NOT AVAILABLE`** (blocked on missing managed endpoints).
- *Qualification Note:* Step 15.6.26 local TLS fixture verification (`vectorforge-postgres-tls-fixture-20261219` / `vectorforge-redis-tls-fixture-20261219`) passed `verify-full` and `rediss://` positive/negative probes, but local fixture success does not substitute for managed-service verification.

---

## 5. Production Compose, Secret-File & Certificate Mount Validation

Verified directly across [docker-compose.production.yml](../docker-compose.production.yml), [.env.production.example](../.env.production.example), [backend/Dockerfile](../backend/Dockerfile), [backend/app/core/secrets.py](../backend/app/core/secrets.py), [backend/app/database/session.py](../backend/app/database/session.py), [backend/app/core/redis.py](../backend/app/core/redis.py), and [docker/Caddyfile](../docker/Caddyfile):

- `docker compose --env-file ... -f docker-compose.production.yml config --quiet` with `VECTORFORGE_IMAGE_TAG=15.6.26-rc3` exited `0`.
- Inside `vectorforge-api:15.6.26-rc3` (`--read-only --user 10001:10001 --cap-drop=ALL --security-opt no-new-privileges:true`), all four `/run/secrets/*` `:ro` mounts (`database_url`, `redis_url`, `postgres_ca.crt`, `redis_ca.crt`) were readable by UID/GID `10001:10001` and resolved via `get_database_url()` and `get_redis_url()` (`RC3_MOUNT_CHECK_EXIT=0`).
- Compose pins `api` limits (`mem_limit: 512m`, `cpus: 1`, `pids_limit: 128`, `expose: 8010`, `read_only: true`, `cap_drop: ALL`, `no-new-privileges:true`, `json-file` `10m` x `3`), `caddy` limits (`128m`, `0.5`, `64`, `NET_BIND_SERVICE`), internal network `vectorforge_internal`, and Caddy `/metrics` `404` block.

---

## 6. Release Gate Decision Matrix (`HOLD / PASS WITH GAPS`)

| Gate | Requirement | Status | Summary |
|---|---|---|---|
| RC3 identity | Exact image digest verified | `PASS` | `sha256:38f558affd1a3fb041aa3a6f99496eebfae446d02adb1133f6555cf022c41dfb` verified |
| Critical CVEs | Zero | `PASS` | `0` CRITICAL (`0` fixable CVEs across all severities) |
| HIGH CVEs | Explicit owner acceptance or patched packages | `PENDING` | `51` unfixed Debian Trixie HIGH findings across `15` unique CVEs; all `PENDING` |
| SBOM | Complete and current | `PASS` | `rc3_sbom.cdx.json` (`244,863` bytes) verified |
| PostgreSQL TLS | Managed `verify-full` succeeds | `NOT AVAILABLE` | Managed PostgreSQL endpoint/CA absent |
| Redis TLS | Managed `rediss://` succeeds | `NOT AVAILABLE` | Managed Redis endpoint/CA absent |
| Secret handling | Protected file mounts work | `PASS` | `_FILE` secret mounts verified in UID `10001` RC3 container |
| Runtime hardening | Verified | `PASS` | Non-root `10001`, read-only rootfs, `cap_drop ALL`, `no-new-privileges`, `pip` removed |
| Data backup | Verified pre-deployment backup | `PASS` | Preserved dumps verified; fresh pre-cutover dump still required at cutover |
| Rollback | Coordinated legacy schema and application plan | `PASS` | Strategy B checklist in `production_rollback_checklist.md` |
| Staging | RC3 validated on dedicated staging endpoints | `PENDING` | Local RC3 validation passed Step 15.6.26; managed staging endpoints unavailable |
| Monitoring | Metrics, logs and health validated | `PASS` | `/health`, `/health/ready`, `/metrics`, Caddy `/metrics` block, JSON logs verified |

---

## 7. External Approval, Cutover & Rollback Packet (`<external-backup-root>\step_15_6_27\`)

- `managed_endpoint_readiness.json`
- `postgres_tls_verification.json`
- `redis_tls_verification.json`
- `owner_risk_acceptance_template.md`
- `production_release_gate_matrix.json`
- `production_cutover_checklist.md`
- `production_rollback_checklist.md`
- `missing_owner_inputs.md`
