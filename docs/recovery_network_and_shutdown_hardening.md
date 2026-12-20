# VectorForge — Internal-Network-Only Recovery & Shutdown Forensics (Step 15.6.12)

This document records the network-isolation redesign, host port-forwarding architectural decision, opt-in Python shutdown diagnostics, regression test suite, three consecutive controlled shutdown cycles, and remaining limitations from **Step 15.6.12**.

> **Verdict:** **`PASS WITH GAPS`**. Network-level isolation (single `--internal` interface, zero host-published ports, direct-IP `172.22.0.2:6379` blocked with `ENETUNREACH`) and 3/3 clean `ExitCode=0` shutdown cycles (`< 1s` each) passed end-to-end. However, because the previous `137` shutdown hang did **not** reproduce on the single-interface `--internal` topology (even using the previous `vectorforge-api:local-staging` image), no `SIGUSR1` hung thread stack occurred and no speculative lifecycle mutation was applied beyond opt-in diagnostics (`VECTORFORGE_SHUTDOWN_DIAGNOSTICS=true`) and regression tests.

---

## 1. Why Host Port Publishing Was Abandoned (`-p` vs. `--internal`)

Earlier testing in Step 15.6.12 established that when a container is attached **only** to a `--internal` Docker bridge network (`vectorforge-recovery-isolated-net-*`), Docker Desktop does **not** activate host port publishing (`-p 127.0.0.1:8014:...` leaves `NetworkSettings.Ports` empty `[]`, `Get-NetTCPConnection` shows `0` listeners, and host requests time out).

Adding a second non-internal bridge solely to publish `127.0.0.1:8014` restores a default route (`0.0.0.0/0`) that permits cross-bridge TCP reachability to `172.22.0.2:6379` on Windows Docker Desktop. Therefore, **no host-published port and no reverse proxy** are used for recovery verification: all API probes execute from a temporary test client container inside the same `--internal` network (`http://vectorforge-api-local-recovery-hardened:8010`).

---

## 2. Single-Interface Internal Network Topology

- **Temporary internal network (removed after testing):** `vectorforge-recovery-isolated-net-f4b75780` (`id=f884b74477d5`, `driver=bridge`, `internal=true`, subnet `172.29.0.0/24`, gateway `172.29.0.1`).
- **Endpoint attachments during testing:**
  - `vectorforge-postgres`: attached temporarily (`172.29.0.2`, alias `vectorforge-recovery-postgres`) while keeping `vectorforge_default` (`172.22.0.3`).
  - `vectorforge-redis-recovery-62c623e9`: attached temporarily (`172.29.0.3`, alias `vectorforge-redis-recovery-62c623e9`) while keeping `vectorforge-redis-recovery-net-62c623e9`.
  - `vectorforge-api-local-recovery-hardened`: attached **exclusively** to `vectorforge-recovery-isolated-net-f4b75780` (`eth0` + `lo` only, no `-p` ports, UID `10001:10001`, `--read-only`, `/tmp` `tmpfs`, `CapDrop=ALL`, `no-new-privileges`, `512 MiB` limit, 1 Uvicorn worker, `--no-proxy-headers`).
- **Route table inside `vectorforge-api-local-recovery-hardened` (`/proc/net/route`):**
  - `eth0` `00001DAC` (`172.29.0.0/24`) only — **no default route (`00000000`)**.

---

## 3. Direct-IP & DNS Network Security Probe Results

From inside `vectorforge-api-local-recovery-hardened` (TCP handshakes only; no Redis protocol commands sent to shared Redis):

| Destination | DNS Resolution | TCP Connect | Outcome |
|---|---|---|---|
| `vectorforge-recovery-postgres:5432` | Yes (`172.29.0.2`) | Connected | Allowed |
| `vectorforge-redis-recovery-62c623e9:6379` | Yes (`172.29.0.3`) | Connected | Allowed |
| `vectorforge-redis:6379` | Failed (`gaierror: [Errno -3] Temporary failure in name resolution`) | Blocked at DNS | Isolated |
| `172.22.0.2:6379` (original Redis IP) | N/A | **Failed (`OSError: [Errno 101] Network is unreachable`)** | **L3 Isolated** |

---

## 4. Python Shutdown Forensics & Implemented Diagnostics

- **Code inspection (`backend/app/`):** Verified background/worker constructs: `ResourceMonitor` (`asyncio.create_task` in [resource_monitor.py](../backend/app/services/resource_monitor.py), cancelled/awaited on stop), `anyio.to_thread.run_sync` in [health.py](../backend/app/api/routes/health.py) and FastAPI sync endpoints, async Redis `aclose()`, and SQLAlchemy `engine.dispose()`.
- **Opt-in shutdown diagnostics implemented ([shutdown_diagnostics.py](../backend/app/core/shutdown_diagnostics.py), [main.py](../backend/app/main.py)):**
  - Disabled by default; enabled solely via `VECTORFORGE_SHUTDOWN_DIAGNOSTICS=true`.
  - Logs UTC + monotonic phase timing (`process_startup`, `lifespan_startup`, `shutdown_started`, `resource_monitor_shutdown_started`, `resource_monitor_shutdown_completed`, `redis_shutdown_completed`, `postgres_disposal_completed`, `lifespan_shutdown_completed`, `atexit_entered`) and full live thread inventories without printing secrets.
  - Registers `faulthandler.register(signal.SIGUSR1, file=sys.stderr, all_threads=True)` without modifying Uvicorn's `SIGTERM` handling.
- **Reproduction investigation findings:**
  - Tested both `vectorforge-api:diag-15-6-12` and `vectorforge-api:local-staging` on `vectorforge-recovery-isolated-net-f4b75780` across `/health/ready`, authenticated CRUD + search, `401` revoked checks, 5 `ResourceMonitor` cycles, and an open HTTP keep-alive socket.
  - **Result:** All runs exited cleanly with **`ExitCode=0` in `1.096s–4.141s`**, so `SIGUSR1` was never triggered on a hang. Lifespan logs showed `asyncio_0` and `AnyIO worker thread`(s) active at `lifespan_shutdown_completed`, then all exiting cleanly within ~2–27 ms before `atexit_entered` (`thread_count=1`, `non_daemon_non_main_threads=[]`).
  - Per strict forensic discipline, no blind thread/daemon workaround was applied because the `137` hang did not reproduce without multi-bridge `-p` host port forwarding.

---

## 5. Regression Tests & Image Build

- Added [test_shutdown_diagnostics.py](../backend/tests/unit/test_shutdown_diagnostics.py) verifying default-off flag, sanitized phase/thread logging, idempotent `SIGUSR1` registration preserving `SIGTERM`, idempotent `ResourceMonitor.stop()`, and 3 repeated FastAPI `TestClient` startup/shutdown cycles leaking zero non-daemon background threads.
- **Verification results:**
  - Ruff (`ruff check .` in `backend/`): **All checks passed**
  - Focused shutdown tests (`tests/unit/test_shutdown_diagnostics.py` + `tests/api/test_app_lifecycle.py`): **`9 passed`**
  - Full backend Pytest suite (isolated against `vectorforge_test` and Redis DB `1`): **`602 passed`**
  - Alembic heads: **`04e499ce2ac0 (head)`**
- Built hardened image **`vectorforge-api:recovery-hardening-15-6-12`** (`c136fa10198f`) using the pinned `python:3.13.9-slim@sha256:326df678c20c78d465db501563f3492d17c42a4afe33a1f2bf5406a1d56b0e86` base without modifying `vectorforge-api:local-staging`.

---

## 6. Three Consecutive Controlled Shutdown Cycles

Each cycle executed `docker start` -> in-network `/health` (`200`), `/health/ready` (`200`), authenticated `GET /collections` (`200`) -> `docker stats` -> `docker stop --timeout 30`:

| Cycle | Pre-Stop Memory / PIDs | Elapsed (s) | Exit Code | OOMKilled | Threads at `atexit_entered` |
|---|---|---:|---:|---|---|
| 1 | `88.91MiB / 512MiB`, PIDs `4` | `0.891` | `0` | `false` | `1` (`non_daemon_non_main=[]`) |
| 2 | `76.7MiB / 512MiB`, PIDs `3` | `0.972` | `0` | `false` | `1` (`non_daemon_non_main=[]`) |
| 3 | `76.16MiB / 512MiB`, PIDs `3` | `0.815` | `0` | `false` | `1` (`non_daemon_non_main=[]`) |

---

## 7. Functional, Database & Infrastructure Integrity

- **In-network E2E API tests (`http://vectorforge-api-local-recovery-hardened:8010`):** `/health` (`200`), `/health/ready` (`200`), Tenant A & Tenant B collection/vector CRUD + cosine search (`200`/`201`/`204`), cross-tenant `GET`/vector/search/`DELETE` (`404`), revoked `staging-secondary` key (`401`), rate-limit headers (`120`/`119`, `30`/`29`), recovery Redis DB `2` `5 -> 14` keys strictly under `vfstage:*` (`DB 0=0`, `DB 1=0`).
- **Database privileges & counts:** `vectorforge_restore_test_0898722c` retains `PUBLIC TEMP=False`, `vectorforge_recovery_app` `CONNECT=True`, `TEMP=False`, `CREATE=False`, and `tenants=2`, `api_keys=3`, `collections=0`, `vectors=0`, Alembic `04e499ce2ac0`.
- **Original infrastructure:** `vectorforge-api-local-staging` (`127.0.0.1:8011`), `vectorforge-postgres` (`vectorforge` `2/6/3/5`, `vectorforge_test` `0/0/0/0`, `vectorforge_staging` `2/3/0/0`), `vectorforge-redis` (`63c1c405c2f2`, `DB 0=911`, `DB 1=0`, `DB 2=5`, AOF healthy), AgentFlow, AsciiDoc, and wine classification containers remain untouched; temporary `vectorforge-recovery-isolated-net-f4b75780` removed after detaching dependencies.

---

## 8. Remaining Limitations

1. Host port publishing on `--internal` Docker bridges does not function on Windows Docker Desktop; external host clients require an explicit reverse proxy or separate non-internal boundary in non-isolated deployments.
2. The `137` hang observed in Steps 15.6.10 and 15.6.11 did not reproduce under the single-interface `--internal` topology, leaving the exact multi-network/`-p` Desktop teardown trigger unproven by a live `SIGUSR1` stack trace.
3. Production deployment still requires managed PostgreSQL PITR, managed Redis with TLS/ACLs, encrypted off-site backups, and formal RPO/RTO validation.
