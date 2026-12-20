# VectorForge — Step 15.6.26: Residual CVE Closure, Runtime Image Minimization & RC3 Qualification

**Date:** 2026-12-19  
**Milestone:** Step 15.6.26  
**Release Candidate:** `vectorforge-api:15.6.26-rc3` (`sha256:38f558affd1a3fb041aa3a6f99496eebfae446d02adb1133f6555cf022c41dfb`)  
**Local Qualification Verdict:** `PASS WITH GAPS`  
**Public Promotion Decision:** `NO-GO (HOLD)` — pending managed PostgreSQL/Redis TLS endpoint verification and owner risk acceptance (or upstream Debian Trixie patches) for the 15 unfixed upstream Debian HIGH CVEs.

---

## 1. Executive Summary & Release Decision

Step 15.6.26 reconciled all `52` HIGH findings from RC2 (`vectorforge-api:15.6.25-rc2`) against the live official Debian Security Tracker and Debian Trixie `apt` repositories, refreshed Trivy `v0.77.0`, evaluated official Python `3.13` slim base images, removed `pip` and its vendored SBOM metadata (`pip/_vendor/bom.cdx.json`) from the final runtime stage of [backend/Dockerfile](../backend/Dockerfile), and built and qualified `vectorforge-api:15.6.26-rc3`.

- **All fixable CVEs eliminated (`0` fixable findings across ALL severities):** Uninstalling `pip` in both `/opt/venv` (builder post-`pip check`) and `/usr/local` (runtime) eliminated all `3` Python SBOM metadata findings (`CVE-2025-47273` HIGH, `CVE-2026-59890` MEDIUM, `GHSA-xmj3-9gf7-h52w` LOW) associated with `setuptools@70.3.0` inside `pip 26.3.1`'s `_vendor` metadata.
- **Zero CRITICAL CVEs (`0`), zero Python runtime dependency CVEs (`0`), zero secrets (`0`).**
- **RC1 and RC2 preserved unchanged** alongside healthy RC1 staging (`vectorforge-api-staging-20261219` at `127.0.0.1:8016`), original PostgreSQL/Redis, and `vectorforge-api-local-staging`.

### Why Local Qualification Is `PASS WITH GAPS` (and Public Release Is `NO-GO`)

1. **51 Upstream Unfixed Debian Trixie 13.8 HIGH Findings (15 unique CVEs across 7 Essential/core Debian source packages):** Confirmed via `security-tracker.debian.org` and `apt-cache policy` that RC3 already runs the latest official Debian Trixie candidates and zero DSAs or Trixie fixes exist yet. All 15 require documented technical assessment (Section 8) and explicit owner risk acceptance before public promotion, plus future rebuilds once Trixie security updates ship.
2. **Managed PostgreSQL / Redis TLS Live Verification (`NOT AVAILABLE`):** External managed endpoints and CA bundles are not provisioned yet; local Step 15.6.24 TLS fixtures passed all positive and negative tests against RC3.

---

## 2. RC2 High CVE Reconciliation & Debian Advisory Status

Full structured matrix stored outside the repository in `<external-backup-root>\step_15_6_26\scan\rc2_high_cve_reconciliation.{json,md}`.

- **Total RC2 HIGH findings reconciled:** `52` (`16` unique CVEs).
- **1 finding (`CVE-2025-47273`, `setuptools@70.3.0`):** Classified as *Component not present in runtime, but still present in scanner metadata* — `importlib.metadata.version("setuptools")` raises `PackageNotFoundError`, `import setuptools` raises `ModuleNotFoundError`, and `setuptools/package_index.py` does not exist; Trivy read `pip/_vendor/bom.cdx.json` (`pkg_resources` only). **Resolved in RC3 (`0` findings).**
- **51 findings (`15` CVEs across `7` Debian source packages):** All `15` classified as *Confirmed vulnerable, no fix currently available* in Debian Trixie (`0` DSAs; `apt-cache policy` `Installed == Candidate`):
  - `ncurses` (`6.5+20250216-2`): `CVE-2025-69720` (`libncursesw6`, `libtinfo6`, `ncurses-base`, `ncurses-bin`) — fixed only in `forky, sid` (`6.6+20260608-2`).
  - `sqlite3` (`3.46.1-7+deb13u2`): `CVE-2026-119373`, `CVE-2026-119374`, `CVE-2026-119379`, `CVE-2026-119586`, `CVE-2026-154739`, `CVE-2026-154740` (`libsqlite3-0`) — Trixie `vulnerable`; `154739`/`154740` remain unfixed even in `sid`.
  - `systemd` (`257.13-1~deb13u1`): `CVE-2026-16742` (`libsystemd0`, `libudev1`) — fixed in `forky, sid`.
  - `acl` (`2.3.2-2+b1`): `CVE-2026-54369` (`libacl1`) — fixed in `forky, sid` (`2.4.0-1`).
  - `util-linux` (`2.41.5-0+deb13u1` / `1:4.16.0-2+really2.41.5-0+deb13u1`): `CVE-2026-76642`, `CVE-2026-78408`, `CVE-2026-78409`, `CVE-2026-78410` across `9` binary packages (`bsdutils`, `libblkid1`, `liblastlog2-2`, `libmount1`, `libsmartcols1`, `libuuid1`, `login`, `mount`, `util-linux`) — fixed in `forky, sid` (`2.42.4-1`).
  - `dpkg` (`1.22.22`): `CVE-2026-91094` — fixed in `forky, sid` (`1.23.12`).
  - `perl` (`5.40.1-6+deb13u1`): `CVE-2026-9538` (`perl-base`) — Trivy status `fix_deferred`, fixed in `forky, sid` (`5.44.0-3`).
- `dpkg -P --dry-run` verified that `ncurses-base`, `ncurses-bin`, `dpkg`, `perl-base`, `util-linux`, and `bsdutils` are `Essential: yes`, while `libsqlite3-0` (`liblastlog2-2`), `libacl1` (`tar`/`sed`/`passwd`/`coreutils`), `libsystemd0` (`util-linux`/`bsdutils`/`apt`), and `libudev1` (`util-linux`/`libapt-pkg7.0`) cannot be purged without breaking Debian base invariants.

---

## 3. Base-Image Selection & Runtime Image Minimization

- **Official Python 3.13 Base-Image Evaluation:**
  - `python:3.13.18-slim-trixie@sha256:493c6c74ffc9a9c235ac232846b1fef2820e08dcdf3ac3218b31a9ca074ff66d` (`43,107,796` bytes, updated `2026-12-19T11:09:01Z`) matches current `python:3.13-slim` and `python:3.13-slim-trixie` manifests on Docker Hub.
  - Older `3.13.17-slim-trixie` (`sha256:d879ed88...`) and `3.13.16-slim-trixie` (`sha256:08b493e9...`) were rejected as stale.
  - `3.13.18-slim-bookworm` (`sha256:2250ab58...`, `44,207,665` bytes) was rejected because Bookworm is also vulnerable on the tracked `ncurses`, `sqlite3`, `systemd`, `acl`, `dpkg`, and `perl` CVEs while carrying older Debian 12 OpenSSL/glibc baselines.
- **Dockerfile Minimization ([backend/Dockerfile](../backend/Dockerfile)):**
  - Builder stage runs `pip==26.3.1`, installs [backend/requirements.prod.txt](../backend/requirements.prod.txt), runs `pip check`, and executes `python -m pip uninstall -y pip`.
  - Runtime stage runs `apt-get update && apt-get upgrade -y --no-install-recommends && rm -rf /var/lib/apt/lists/*`, then removes system `/usr/local` pip (`/usr/local/bin/python -m pip uninstall -y pip`) and `/usr/local/lib/python3.13/ensurepip`.
  - **In-container proofs on `vectorforge-api:15.6.26-rc3`:**
    - `python -m pip --version` -> exit `1` (`No module named pip`); `/usr/local/bin/python -m pip --version` -> exit `1` (`No module named pip`).
    - `python -m ensurepip --version` -> exit `1` (`No module named ensurepip`).
    - `importlib.metadata.version('setuptools')` -> `PackageNotFoundError`.
    - `30` runtime Python distributions retained (`HAS_PIP=False`); `fastapi==0.167.0`, `numpy==2.5.5`, `psycopg==3.3.10`, `pgvector==0.5.1`, `redis==8.2.0`, `SQLAlchemy==2.1.10`, and `app.main.app` all import cleanly; `gcc`, `curl`, `git`, `pip`, `pip3` all absent.
    - Non-root `USER 10001:10001`, image size `86,241,535` bytes (`89,537,375` RC1; `94,145,607` RC2).

---

## 4. Trivy v0.77.0 Scan Comparison (RC1 -> RC2 -> RC3)

- **Scanner:** `trivy.exe` `v0.77.0` (SHA-256 `74620B113B62939FEBD6C6665A211EDEC41AD9692D5685EC19C474EEF3C161A6`)
- **Vulnerability DB:** Version `2`, `UpdatedAt: 2026-12-19T13:11:26.326022121Z`, `DownloadedAt: 2026-12-19T16:07:48.5823103Z` (`--download-db-only` exit `0`).
- **RC2 Fresh Rescan Baseline:** Identical `205` findings (`0` CRITICAL, `52` HIGH, `73` MEDIUM, `69` LOW, `11` UNKNOWN).

| Metric | RC1 | RC2 | RC3 | RC2 -> RC3 Delta |
|---|---:|---:|---:|---:|
| Total Findings | `598` | `205` | `202` | `-3` (`setuptools@70.3.0` metadata removed) |
| CRITICAL | `6` (`6` fixable) | `0` | `0` | `0` |
| HIGH | `131` (`80` fixable / `51` unfixed) | `52` (`1` fixable / `51` unfixed) | `51` (`0` fixable / `51` unfixed) | `-1` (`CVE-2025-47273` removed) |
| MEDIUM | `251` (`179` fixable / `72` unfixed) | `73` (`1` fixable / `72` unfixed) | `72` (`0` fixable / `72` unfixed) | `-1` (`CVE-2026-59890` removed) |
| LOW | `196` (`128` fixable / `68` unfixed) | `69` (`1` fixable / `68` unfixed) | `68` (`0` fixable / `68` unfixed) | `-1` (`GHSA-xmj3-9gf7-h52w` removed) |
| UNKNOWN | `14` (`3` fixable / `11` unfixed) | `11` (`0` fixable / `11` unfixed) | `11` (`0` fixable / `11` unfixed) | `0` |
| Fixable Findings (All Severities) | `396` | `3` | `0` | `-3` (`-100%`) |
| Python Package Findings | `12` (`pip 25.2`) | `3` (`setuptools@70.3.0`) | `0` | `-3` (`-100%`) |
| Secrets Found | `0` | `0` | `0` | `0` |

### Report & SBOM SHA-256 Checksums (`<external-backup-root>\step_15_6_26\scan\`)

| File | Bytes | SHA-256 |
|---|---:|---|
| `rc3_vulnerability_report.json` | `1,101,966` | `336eafb1cbe5a84e24d6aed23c521ac63651343d9c700ca81d09aa285322cf36` |
| `rc3_vulnerability_report.txt` | `229,517` | `fbf8367a915ea97b73a3c003d8c85f800494eed48ff1ab94974da3be3f8e1b58` |
| `rc3_sbom.cdx.json` | `244,863` | `2308b289bbe62d9a9df38a7dc4de2aaa13844bdb93fc374dac6be61e9feddadc` |
| `rc3_image_identity.json` | `486` | `d7164562ddf1b07d092813618cbae4b0d0487d423f8091c627b1d6dbc7857de1` |
| `rc3_scanner_metadata.json` | `750` | `8cc955e71dd31befd4fdd2915b63a3e830476eff8f9e4b9a071620ff53a96b9f` |
| `rc2_vs_rc3_cve_comparison.json` | `2,049` | `f7c77accb1735d057608b10d2b863bb0071e83b6c5e41c208e93585b1811dcf4` |
| `rc2_high_cve_reconciliation.json` | `72,039` | `fd6637073b829db2dd9b09eaaa60b681a810708f4641a1a469bb74a6a99faa53` |
| `rc2_high_cve_reconciliation.md` | `11,331` | `0bad74fcfb1ec8beb2960fd6f0fa0a01dc9b82916600798ab8a2ebd36dc986a5` |

---

## 5. Application Test Suite & Compose Validation

- `ruff check .` (`backend`): `All checks passed!` (exit `0`).
- `pip check` (`.venv`): `No broken requirements found.` (exit `0`).
- `pytest tests/unit -q`: `418 passed` (`16.34s`, exit `0`) — includes [test_secret_files.py](../backend/tests/unit/test_secret_files.py) and updated Dockerfile checks in [test_production_http_security.py](../backend/tests/unit/test_production_http_security.py).
- `pytest tests/integration -q` (`TEST_DATABASE_URL=127.0.0.1:5437/vectorforge_restore_test_int_pytest`): `69 passed` (`52.32s`, exit `0`).
- `pytest tests/api -q` (`TEST_REDIS_URL=redis://127.0.0.1:6381/1`): `154 passed` (`46.91s`, exit `0`).
- **Combined suite total:** `641 passed, 0 failed, 0 skipped`.
- `docker compose --env-file ... -f docker-compose.production.yml config --quiet`: exit `0`.

---

## 6. Hardened RC3 Runtime Validation (`127.0.0.1:8019`)

- **Database:** `vectorforge_restore_test_rc3_20261219` on `vectorforge-pgvector-dr-rehearsal`, restored from `vf_pg_20261219T143358Z_42bee8a6.dump`, Alembic `7f3c2a9b41e0`, `pgvector 1.0.0`, least-privilege role `vectorforge_rc3_20261219_app`.
- **Redis:** `vectorforge-redis-rc3-20261219` on isolated `vectorforge-rc3-20261219-net` (`128m`, `999:1000`, `--read-only`, `no-new-privileges`, `:ro` password config, prefix `vfrc3_20261219`).
- **API container (`vectorforge-api-rc3-validation`):** `10001:10001`, `--read-only`, `--cap-drop=ALL`, `no-new-privileges:true`, `512m` RAM, `1` CPU, `128` PIDs, `--restart no`, `DATABASE_URL_FILE` & `VECTORFORGE_REDIS_URL_FILE` mounts.
- **Verified checks:**
  - `/health` (`200`, `X-Request-ID`), `/health/ready` (`200`, `postgres: ok`, `redis: ok`), `/docs` (`404`), `/metrics` (`200`).
  - `401` on missing/invalid API keys; `404` cross-tenant isolation.
  - Float32 readback (`0.1234567890123456` -> `0.12345679104328156`), metadata hydration, `top_k=1`, deterministic `(distance, vector_id)` ties across `cosine`, `euclidean`, and `manhattan`.
  - Zero-vector rules (Euclidean `200`, Manhattan `200`, Cosine zero query `422`, Cosine zero candidate `422`) and `422` numeric validation (`NaN`, overflow, underflow, dimension mismatch).
  - Sequential cosine search (`n=20`): `min=19.846 ms`, `p50=21.185 ms`, `p95=25.584 ms`, `max=33.268 ms`.
  - Resource usage: `88.04MiB / 512MiB` (`17.19%`, `7` PIDs) for RC3 API; `3.781MiB / 128MiB` (`2.95%`, `6` PIDs) for RC3 Redis.
  - Structured JSON logs with `0` leaked secrets; Redis `vfrc3_20261219:*` rate-limit and usage accounting keys verified; `0.501s` SIGTERM shutdown and clean restart readiness (`poll 4`); temporary validation tenants deleted restoring `(2, 6, 3, 5)`.

---

## 7. PostgreSQL & Redis TLS Status (Local Fixtures vs Managed Endpoints)

| Target | Result | Evidence |
|---|---|---|
| Local PostgreSQL TLS fixture (`vectorforge-postgres-tls-fixture-20261219`) | `PASS` | `sslmode=verify-full` + `DATABASE_URL_FILE` + `:ro` CA passed `/health/ready` & authenticated search; wrong CA, wrong hostname, and plaintext rejected (`pg=unavailable`). |
| Local Redis TLS fixture (`vectorforge-redis-tls-fixture-20261219`) | `PASS` | `rediss://` + `ssl_cert_reqs=required` + `VECTORFORGE_REDIS_URL_FILE` + `:ro` CA passed; wrong CA, wrong hostname, plaintext (`ConnectionError`), and invalid ACL password (`AuthenticationError`) rejected. `vftls26:*` keys cleaned (`7` removed, `0` remaining); `0` secret leaks in logs. |
| Managed PostgreSQL TLS | `NOT AVAILABLE` | No owner-provided managed endpoint, credentials, or CA bundle provisioned yet. |
| Managed Redis TLS | `NOT AVAILABLE` | No owner-provided managed endpoint, credentials, or CA bundle provisioned yet. |

---

## 8. Residual Vulnerability Risk Register (All 15 Debian Trixie 13.8 HIGH CVEs)

Full structured JSON stored in `<external-backup-root>\step_15_6_26\scan\rc3_residual_risk_register.json`. All 15 entries are confirmed unfixed in official Debian Trixie, exist in `Essential: yes` or required base libraries, have zero direct HTTP/network exposure in VectorForge, and are mitigated at runtime via non-root `10001:10001`, read-only rootfs, `cap_drop: ALL`, `no-new-privileges:true`, and `512m` memory cap. **Owner risk acceptance is required prior to public promotion.**

| CVE | Source Pkg (`Installed`) | Trixie / Upstream | Runtime Reason & Affected Code Context | Mitigation | Owner Decision |
|---|---|---|---|---|---|
| `CVE-2025-69720` | `ncurses` (`6.5+20250216-2`) | `vulnerable` (fixed `forky, sid`) | Essential base / terminal libs; overflow in `infocmp` CLI (`progs/infocmp.c`), unused by API | Non-root, ro rootfs, no shell ingress | Accept / rebuild on DSA |
| `CVE-2026-119373` | `sqlite3` (`3.46.1-7+deb13u2`) | `vulnerable` (fixed `forky, sid`) | Required by `liblastlog2-2`; FTS5 `fts5MergeRowidLists()`, app uses PostgreSQL only | PostgreSQL-only DB, ro rootfs | Accept / rebuild on DSA |
| `CVE-2026-119374` | `sqlite3` (`3.46.1-7+deb13u2`) | `vulnerable` (fixed `forky, sid`) | Required by `liblastlog2-2`; FTS5 `fts5DoSecureDelete()`, app uses PostgreSQL only | PostgreSQL-only DB, ro rootfs | Accept / rebuild on DSA |
| `CVE-2026-119379` | `sqlite3` (`3.46.1-7+deb13u2`) | `vulnerable` (fixed `forky, sid`) | Required by `liblastlog2-2`; session ext `sqlite3changeset_apply()`, unused | PostgreSQL-only DB, ro rootfs | Accept / rebuild on DSA |
| `CVE-2026-119586` | `sqlite3` (`3.46.1-7+deb13u2`) | `vulnerable` (fixed `sid`) | Required by `liblastlog2-2`; CLI `.recover` dot-command injection, unused | PostgreSQL-only DB, ro rootfs | Accept / rebuild on DSA |
| `CVE-2026-154739` | `sqlite3` (`3.46.1-7+deb13u2`) | `vulnerable` (unfixed `sid`) | Required by `liblastlog2-2`; FTS5 `NEAR` overflow, app uses PostgreSQL only | PostgreSQL-only DB, ro rootfs | Accept / rebuild on DSA |
| `CVE-2026-154740` | `sqlite3` (`3.46.1-7+deb13u2`) | `vulnerable` (unfixed `sid`) | Required by `liblastlog2-2`; FTS5 prefix overflow, app uses PostgreSQL only | PostgreSQL-only DB, ro rootfs | Accept / rebuild on DSA |
| `CVE-2026-16742` | `systemd` (`257.13-1~deb13u1`) | `vulnerable` (fixed `forky, sid`) | Required by `util-linux`/`apt`; `systemd-homed` LPE (`systemd-homed` not running) | Single-PID Uvicorn, non-root, no systemd | Accept / rebuild on DSA |
| `CVE-2026-54369` | `acl` (`2.3.2-2+b1`) | `vulnerable` (fixed `forky, sid`) | Required by `tar`/`sed`/`passwd`/`coreutils`; `libacl` symlink traversal on privileged callers | Non-root `10001`, ro rootfs, `no-new-privileges` | Accept / rebuild on DSA |
| `CVE-2026-76642` | `util-linux` (`2.41.5-0+deb13u1`) | `vulnerable` (fixed `forky, sid`) | Essential / `util-linux` family; `mount` helper hook escalation | `cap_drop: ALL`, `no-new-privileges`, ro rootfs | Accept / rebuild on DSA |
| `CVE-2026-78408` | `util-linux` (`2.41.5-0+deb13u1`) | `vulnerable` (fixed `forky, sid`) | Essential / `util-linux` family; `nsenter --join-cgroup` fd inheritance | `cap_drop: ALL`, `no-new-privileges`, non-root | Accept / rebuild on DSA |
| `CVE-2026-78409` | `util-linux` (`2.41.5-0+deb13u1`) | `vulnerable` (fixed `forky, sid`) | Essential / `util-linux` family; `X-mount.subdir` traversal | `cap_drop: ALL`, `no-new-privileges`, ro rootfs | Accept / rebuild on DSA |
| `CVE-2026-78410` | `util-linux` (`2.41.5-0+deb13u1`) | `vulnerable` (fixed `forky, sid`) | Essential / `util-linux` family; `X-mount.owner`/`mode` redirect | `cap_drop: ALL`, `no-new-privileges`, ro rootfs | Accept / rebuild on DSA |
| `CVE-2026-91094` | `dpkg` (`1.22.22`) | `vulnerable` (fixed `forky, sid`) | Essential; `dpkg-source` 3.0 (quilt) `.pc` symlink traversal, unused at runtime | `dpkg-source` unused, ro rootfs, non-root | Accept / rebuild on DSA |
| `CVE-2026-9538` | `perl` (`5.40.1-6+deb13u1`) | `vulnerable` (fixed `forky, sid`) | Essential (`perl-base`); Perl `Archive::Tar` memory exhaustion, unused | Perl unused by API, `512m` mem limit | Accept / rebuild on DSA |
