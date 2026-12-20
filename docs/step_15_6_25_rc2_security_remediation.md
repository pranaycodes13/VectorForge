# VectorForge — Step 15.6.25: Base-Image CVE Remediation, RC2 Build & Production Compose TLS Hardening

**Date:** 2026-12-19  
**Milestone:** Step 15.6.25  
**Release Candidate:** `vectorforge-api:15.6.25-rc2`  
**Overall Verdict:** `PASS WITH GAPS`

---

## 1. Executive Summary

Step 15.6.25 remediated all `6` CRITICAL CVEs and all `80` fixable Debian HIGH CVEs identified in RC1 (`vectorforge-api:15.6.21-rc1`) by rebasing [backend/Dockerfile](../backend/Dockerfile) onto a digest-pinned patched base image (`python:3.13.18-slim-trixie@sha256:493c6c74ffc9a9c235ac232846b1fef2820e08dcdf3ac3218b31a9ca074ff66d`), applying `apt-get upgrade`, upgrading `pip` to `26.3.1`, and removing `ensurepip` from the runtime image.

In parallel, file-based secret loading (`DATABASE_URL_FILE`, `VECTORFORGE_REDIS_URL_FILE`) was implemented in [backend/app/core/secrets.py](../backend/app/core/secrets.py), [backend/app/database/session.py](../backend/app/database/session.py), and [backend/app/core/redis.py](../backend/app/core/redis.py), and [docker-compose.production.yml](../docker-compose.production.yml) plus [.env.production.example](../.env.production.example) were hardened with container resource bounds, log rotation, read-only `/run/secrets/*` mounts, and strict `sslmode=verify-full` / `ssl_cert_reqs=required` guidance.

RC1 (`vectorforge-api:15.6.21-rc1`, `sha256:4201f679e74f18c41abe1e70c187b25fac8a8fee7a3c4283fa7b730f5b2f8be5`) and the running RC1 local staging container (`vectorforge-api-staging-20261219` at `127.0.0.1:8016`) remain completely untouched.

### Why Verdict Is `PASS WITH GAPS`

1. **Managed PostgreSQL/Redis TLS endpoints are `NOT AVAILABLE`:** Real external managed endpoints and CA bundles have not been provisioned, so live managed TLS verification remains pending prior to public cutover. All PostgreSQL (`sslmode=verify-full`) and Redis (`rediss://`, `ssl_cert_reqs=required`) positive and negative TLS checks passed against the preserved Step 15.6.24 local TLS fixtures.
2. **Upstream Unfixed Debian Trixie 13.8 Findings (`51` HIGH):** Trivy `v0.77.0` reports `51` unfixed HIGH findings in Debian 13.8 base packages (`libsqlite3-0`, `util-linux` family, `ncurses`, `systemd`, `dpkg`, `libacl1`, `perl-base`) with no upstream Debian security fix available in the scanned vulnerability DB (`2026-12-19T13:11:26Z`).
3. **One Fixable SBOM Artifact Finding (`setuptools@70.3.0`):** `pip 26.3.1` ships `pip/_vendor/bom.cdx.json` and `vendor.txt` listing `setuptools==70.3.0` (vendoring `pkg_resources` only). Trivy flags `CVE-2025-47273` (HIGH), `CVE-2026-59890` (MEDIUM), and `GHSA-xmj3-9gf7-h52w` (LOW) against `setuptools@70.3.0`. Verification inside `vectorforge-api:15.6.25-rc2` confirmed `setuptools` is not installed as a runtime distribution and `setuptools/package_index.py` and `setuptools/wheel.py` do not exist in the container; however, the finding remains flagged in the image SBOM/scan until `pip` is removed from the runtime stage in a follow-up RC.

---

## 2. Image Identity Comparison (RC1 vs RC2)

| Property | RC1 (`vectorforge-api:15.6.21-rc1`) | RC2 (`vectorforge-api:15.6.25-rc2`) |
|---|---|---|
| Image ID | `sha256:4201f679e74f18c41abe1e70c187b25fac8a8fee7a3c4283fa7b730f5b2f8be5` | `sha256:a1c5fbb661a064c7b7c51f374e1bb846298467842a3bf2268c55e7cc881dacbc` |
| Architecture | `linux/amd64` | `linux/amd64` |
| Base OS | Debian `13.2` (trixie) | Debian `13.8` (trixie) |
| Python Version | `3.13.9` | `3.13.18` |
| OpenSSL | `3.5.4` | `3.5.10-1~deb13u1` |
| `perl-base` | unpatched RC1 | `5.40.1-6+deb13u1` |
| `libc6` | unpatched RC1 | `2.41-12+deb13u6` |
| `util-linux` | unpatched RC1 | `2.41.5-0+deb13u1` |
| `libsqlite3-0` | unpatched RC1 | `3.46.1-7+deb13u2` |
| `libpcre2-8-0` | unpatched RC1 | `10.46-1~deb13u3` |
| `pip` | `25.2` | `26.3.1` (`/opt/venv` and `/usr/local`) |
| Runtime UID/GID | `10001:10001` | `10001:10001` |
| Build Tools in Runtime (`gcc`/`curl`/`git`) | absent | absent |

---

## 3. Trivy v0.77.0 Vulnerability Delta

- **Scanner:** `trivy.exe` `v0.77.0` (verified SHA-256 `74620b113b62939febd6c6665a211edec41ad9692d5685ec19c474eef3c161a6`)
- **Vulnerability DB:** Version `2`, `UpdatedAt`: `2026-12-19T13:11:26.326022121Z`
- **Artifacts:** `<external-backup-root>\step_15_6_25\scan\rc2_vulnerability_report.{json,txt}`, `rc2_sbom.cdx.json`, `rc2_image_identity.json`, `rc2_scanner_metadata.json`, `rc1_vs_rc2_cve_comparison.json`

| Metric | RC1 | RC2 | Delta |
|---|---:|---:|---:|
| Total Findings | `598` | `205` | `-393` (`-65.7%`) |
| CRITICAL (Fixable / Unfixed) | `6` (`6` / `0`) | `0` (`0` / `0`) | `-6` (`-100%`) |
| HIGH (Fixable / Unfixed) | `131` (`80` / `51`) | `52` (`1` / `51`) | `-79` (`-60.3%`) |
| MEDIUM (Fixable / Unfixed) | `251` (`179` / `72`) | `73` (`1` / `72`) | `-178` (`-70.9%`) |
| LOW (Fixable / Unfixed) | `196` (`128` / `68`) | `69` (`1` / `68`) | `-127` (`-64.8%`) |
| UNKNOWN (Fixable / Unfixed) | `14` (`3` / `11`) | `11` (`0` / `11`) | `-3` (`-21.4%`) |
| Unique Affected Packages | `53` | `46` | `-7` |
| Secrets Detected | `0` | `0` | `0` |
| VectorForge App Python Dependency CVEs | `0` | `0` | `0` |

- **Findings Resolved by Upgrade/Patch:** `390` (`100%` of RC1 CRITICALs in OpenSSL and Perl, all `80` RC1 fixable Debian HIGHs, all `pip 25.2` CVEs).
- **Still Present:** `202` (all unfixed upstream Debian 13.8 OS findings).
- **Newly Flagged in RC2 (`3`):** `CVE-2025-47273` (HIGH), `CVE-2026-59890` (MEDIUM), `GHSA-xmj3-9gf7-h52w` (LOW) on `setuptools@70.3.0` via `pip 26.3.1`'s `_vendor/bom.cdx.json`.

---

## 4. Application, Compose, and Template Hardening

1. **Secret-File Loading (`_FILE` support):**
   - Added `resolve_env_or_file_secret()` in [backend/app/core/secrets.py](../backend/app/core/secrets.py) with a `16 KiB` cap, UTF-8/NUL validation, empty/whitespace rejection, and conflict rejection when both direct env and `_FILE` env variables are set (without logging secret values).
   - Wired `DATABASE_URL_FILE` in [backend/app/database/session.py](../backend/app/database/session.py) and `VECTORFORGE_REDIS_URL_FILE` in [backend/app/core/redis.py](../backend/app/core/redis.py).
   - Added unit tests in [backend/tests/unit/test_secret_files.py](../backend/tests/unit/test_secret_files.py).
2. **Production Compose & Template Hardening:**
   - [docker-compose.production.yml](../docker-compose.production.yml): pinned `api` resource bounds (`mem_limit: 512m`, `cpus: 1.0`, `pids_limit: 128`) and `caddy` bounds (`128m`, `0.5`, `64`), added `json-file` log rotation (`10m`, `3` files), switched `api` to `DATABASE_URL_FILE=/run/secrets/database_url` and `VECTORFORGE_REDIS_URL_FILE=/run/secrets/redis_url`, and mounted host secret and CA files `:ro` under `/run/secrets/*`.
   - [.env.production.example](../.env.production.example): replaced credential-bearing placeholders with secret-file and CA-file paths plus `sslmode=verify-full` and `ssl_cert_reqs=required` examples.
   - Updated Compose/Dockerfile security regression checks in [backend/tests/unit/test_production_http_security.py](../backend/tests/unit/test_production_http_security.py).

---

## 5. Verification Gates Executed

### 5.1 Code Quality & Backend Test Suite

- `ruff check` on `backend`: exit `0` (`All checks passed!`)
- `pip check` in `.venv`: exit `0`
- Unit suite (`tests/unit`): `418 passed` (`6.13s`)
- Integration suite (`tests/integration` against `127.0.0.1:5437/vectorforge_restore_test_int_pytest` and `redis://127.0.0.1:6381/1`): `69 passed` (`88.48s`)
- API suite (`tests/api`): `154 passed` (`45.27s`)
- **Total:** `641 passed, 0 failed, 0 skipped`

### 5.2 Hardened Compose & Non-Root Secret Mount Check

- `docker compose --env-file ... -f docker-compose.production.yml config --quiet`: exit `0`
- Inside `vectorforge-api:15.6.25-rc2` running with `--read-only --user 10001:10001 --cap-drop=ALL --security-opt no-new-privileges:true`:
  - UID/GID verified `10001:10001`
  - `/run/secrets/{database_url,redis_url,postgres_ca.crt,redis_ca.crt}` all readable non-empty
  - Write attempts to `/run/secrets/*` blocked (`OSError`)
  - `get_database_url()` and `get_redis_url()` resolved cleanly from `*_FILE`

### 5.3 Isolated RC2 Runtime & Small Performance Check (`127.0.0.1:8018`)

- **Database:** `vectorforge_restore_test_rc2_20261219` on `vectorforge-pgvector-dr-rehearsal`, restored from Step 15.6.22 backup `vf_pg_20261219T143358Z_42bee8a6.dump` (SHA-256 `82ee5317c156229e7eb21e6d83bc5e380f4205afe142373a3c23180b86cb5d3c`), Alembic `7f3c2a9b41e0`, `pgvector 1.0.0`, `COLLATE "C"` on `vectors.vector_id`, least-privilege role `vectorforge_rc2_20261219_app`.
- **Redis:** `vectorforge-redis-rc2-20261219` (`128m`, `999:1000`, `--read-only`, `no-new-privileges`, `requirepass` via `:ro` config, isolated network `vectorforge-rc2-20261219-net`).
- **Validated Behavior on `vectorforge-api-rc2-validation`:**
  - `/health` (`200`), `/health/ready` (`200`, `postgres: ok`, `redis: ok`), `/docs` (`404`), `/metrics` (`200`)
  - Missing/invalid auth rejected (`401`), cross-tenant collection access rejected (`404`)
  - Float32 storage/readback confirmed (`0.1234567890123456` -> `0.12345679104328156`)
  - Exact `cosine`, `euclidean`, and `manhattan` search + deterministic `(distance, vector_id)` tie-breaking (`tie_a`, `tie_b`) verified
  - Zero-vector contract: Euclidean `200`, Manhattan `200`, Cosine zero query `422`, Cosine zero candidate `422`
  - Numeric validation (`NaN`, overflow, underflow, dimension mismatch) returned `422`
  - Sequential search latency (`n=20`): `min=19.420 ms`, `p50=20.911 ms`, `p95=23.537 ms`, `max=35.542 ms`
  - Resource usage: `84.92MiB / 512MiB` (`16.59%`, `7` PIDs) for API; `8.746MiB / 128MiB` (`6.83%`, `6` PIDs) for RC2 Redis
  - Structured JSON logs with `request_id` verified (`0` secret leaks); SIGTERM clean shutdown (`3.659s`) and restart readiness verified; temporary validation tenants removed restoring counts `(2, 6, 3, 5)`.

### 5.4 Isolated RC2 PostgreSQL & Redis TLS Validation

Using the preserved Step 15.6.24 TLS fixtures (`vectorforge-postgres-tls-fixture-20261219`, `vectorforge-redis-tls-fixture-20261219`) with `DATABASE_URL_FILE`, `VECTORFORGE_REDIS_URL_FILE`, and `:ro` CA mounts:

- `/health/ready`: `200` (`postgres: ok`, `redis: ok`) over `sslmode=verify-full` + `rediss://` (`ssl_cert_reqs=required`)
- Authenticated `/collections` (`200`) and `/collections/{name}/search` (`200`) over TLS
- Zero credential leaks in container logs
- Negative TLS probes inside `vectorforge-api:15.6.25-rc2`:
  - `neg_pg_wrong_ca`: rejected (`pg=unavailable`)
  - `neg_pg_wrong_host`: rejected (`pg=unavailable`)
  - `neg_pg_plaintext`: rejected (`pg=unavailable`)
  - `neg_redis_wrong_ca`: rejected (`redis=unavailable (ConnectionError)`)
  - `neg_redis_wrong_host`: rejected (`redis=unavailable (ConnectionError)`)
  - `neg_redis_plaintext`: rejected (`redis=unavailable (ConnectionError)`)
- Temporary `vftls25:*` Redis keys cleaned (`removed=8`, `remaining=0`), and TLS fixture containers returned to stopped state.

---

## 6. Rollback & Preservation Posture

- **RC1 Preserved:** `vectorforge-api:15.6.21-rc1` (`sha256:4201f679...`) remains un-overwritten in local Docker image storage, and `vectorforge-api-staging-20261219` remains running and healthy on `127.0.0.1:8016`.
- **Database Compatibility:** RC2 introduces no Alembic schema migration beyond `7f3c2a9b41e0`; rolling back application containers between RC2 and RC1 requires no schema downgrade.
- **Original Services Untouched:** `vectorforge-postgres`, `vectorforge-redis`, and stopped `vectorforge-api-local-staging` were not restarted or modified.
- **Follow-Up Recommendation:** Before any RC3 build, strip `pip` from the final runtime stage after `/opt/venv` installation so `pip/_vendor/bom.cdx.json` cannot generate false-positive `setuptools@70.3.0` CVEs, and execute live managed PostgreSQL/Redis TLS verification once managed endpoints and CA files are supplied.
