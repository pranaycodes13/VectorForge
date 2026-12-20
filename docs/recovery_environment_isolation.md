# VectorForge — Recovery Environment Isolation & Security Closure (Step 15.6.11)

This document records the hardening and verification work executed in **Step 15.6.11** to address the network-reachability, `PUBLIC TEMP`, and shutdown diagnostic gaps observed in Step 15.6.10.

> **Honest outcome:** Verdict is **`PASS WITH GAPS`**. Database privilege hardening (`PUBLIC TEMPORARY` revoked) and isolated DNS decoupling passed cleanly, and all functional/isolation API tests passed. Two real environment/runtime gaps were confirmed empirically: (1) Docker Desktop VM cross-bridge IP routing still reaches `172.22.0.2:6379` via the non-internal recovery-Redis gateway even without `vectorforge_default` attachment, and (2) `vectorforge-api-local-recovery-isolated` still exited with `137` (`oom_killed=false`) after `43.905s` despite a 30-second graceful stop timeout and completed Uvicorn/lifespan logs.

---

## 1. Previous `vectorforge_default` Reachability Gap

In Step 15.6.10, `vectorforge-api-local-recovery` attached to `vectorforge_default` solely to reach `vectorforge-postgres:5432`. Because `vectorforge-redis` is also attached to `vectorforge_default` (`172.22.0.2:6379`), any container on `vectorforge_default` can resolve and reach the shared development/staging Redis service.

---

## 2. Dedicated PostgreSQL Recovery Network Design

To decouple the recovery API from `vectorforge_default`:
1. Created a temporary internal bridge network: `vectorforge-recovery-postgres-net-b91e61f8` (`subnet: 172.28.0.0/24`, `--internal`).
2. Temporarily attached `vectorforge-postgres` (`172.28.0.2`) to that network with DNS alias `vectorforge-recovery-postgres`.
3. Configured `.env.local-recovery-isolated` (`DATABASE_URL`) to point exclusively to `vectorforge-recovery-postgres:5432/vectorforge_restore_test_0898722c` as `vectorforge_recovery_app`, and configured `VECTORFORGE_REDIS_URL` to `redis://vectorforge-redis-recovery-62c623e9:6379/2` with prefix `vfstage` and an independent `>= 32`-byte pre-auth IP HMAC secret.
4. Created `vectorforge-api-local-recovery-isolated` (`127.0.0.1:8013:8010`) attached **only** to `vectorforge-recovery-postgres-net-b91e61f8` and `vectorforge-redis-recovery-net-62c623e9`, with **zero** attachment to `vectorforge_default`, AgentFlow, or AsciiDoc networks.

---

## 3. Network-Level Reachability Test Results

From inside `vectorforge-api-local-recovery-isolated` (TCP handshakes only; no Redis protocol commands sent to shared Redis):

| Destination | DNS Resolution | TCP Connect | Result |
|---|---|---|---|
| `vectorforge-recovery-postgres:5432` | Yes (`172.28.0.2`) | Connected | Allowed |
| `vectorforge-redis-recovery-62c623e9:6379` | Yes (`172.23.0.2`) | Connected | Allowed |
| `vectorforge-redis:6379` (DNS) | Failed (`gaierror: [Errno -2] Name or service not known`) | Blocked by isolated DNS | Blocked at DNS |
| `172.22.0.2:6379` (shared Redis IP) | N/A | **Connected** | **Confirmed Gap** |

**Root cause of direct-IP reachability (`172.22.0.2:6379`):** Container `/proc/net/route` showed `eth0` (`vectorforge-recovery-postgres-net-b91e61f8`, `--internal`) has only the local `172.28.0.0/24` route and no default gateway, whereas `eth1` (`vectorforge-redis-recovery-net-62c623e9`, `internal: false` required to publish `127.0.0.1:8013:8010`) provides default gateway `172.23.0.1`, which routes cross-bridge traffic to `172.22.0.2` in the Windows Docker Desktop VM. Eliminating this cross-bridge L3 path requires host/VM network ACLs or separate host/Redis instances (such as managed production Redis in a dedicated VPC/security group with authentication/ACLs).

---

## 4. Scoped `PUBLIC TEMP` Revocation & Effective Role Privileges

Executed strictly inside `vectorforge_restore_test_0898722c`:
```sql
REVOKE TEMPORARY ON DATABASE vectorforge_restore_test_0898722c FROM PUBLIC;
```
Verified via PostgreSQL privilege functions (`has_database_privilege`, `has_schema_privilege`, `has_table_privilege`):
- `vectorforge_recovery_app` retained `CONNECT` (`True`), schema `public` `USAGE` (`True`), `SELECT` on `tenants`/`api_keys`, and `SELECT/INSERT/DELETE` on `collections`/`vectors`.
- `vectorforge_recovery_app` effective `TEMP` on `vectorforge_restore_test_0898722c` changed from `True` to `False`; `CREATE` on database/schema and table-wide `UPDATE` remained `False`.
- **Regression test:** `CREATE TEMP TABLE _tmp_reg_test (x int);` as `vectorforge_recovery_app` raised `InsufficientPrivilege: permission denied to create temporary tables in database "vectorforge_restore_test_0898722c"`; normal `SELECT` queries continued succeeding.
- Original databases (`vectorforge_staging`, `vectorforge`, `vectorforge_test`) remained unaltered.

---

## 5. Exit Code 137 Diagnosis & Graceful Shutdown Verification

- **Old container (`vectorforge-api-local-recovery`, `a882ebe22aa3`):**
  - Observed `ExitCode=137`, `OOMKilled=false`, `Error=""`, `Memory=536870912`, `StopSignal=SIGTERM (default)`, `StopTimeout=null` (10s default); `docker events` returned `[]`. Logs ended with `INFO: Shutting down` -> `INFO: Waiting for application shutdown.` -> `INFO: Application shutdown complete.` -> `INFO: Finished server process [1]`.
  - Diagnosis per evidence rules: `SIGKILL without enough evidence to identify the cause` (`OOMKilled=false` rules out a Docker-recorded OOM kill).
- **New isolated container (`vectorforge-api-local-recovery-isolated`, `72ba5d04cb6e`, `--stop-timeout=30`):**
  - Pre-stop metrics: `MemUsage=76.92MiB / 512MiB` (`15.02%`), `PIDs=3`, `OOMKilled=false`, `health=healthy`.
  - Executed `docker stop --time 30 vectorforge-api-local-recovery-isolated`: elapsed **`43.905s`**, final `ExitCode=137`, `OOMKilled=false`.
  - Logs again showed FastAPI lifespan and Uvicorn completed (`Application shutdown complete.`, `Finished server process [1]`) with zero monitor/Redis/PostgreSQL cleanup error logs, proving Python PID `1` did not exit cleanly after `Finished server process [1]` within the 30-second window and was terminated by Docker via `SIGKILL`. Further source-level investigation (e.g., inspecting daemon/thread termination in `PIDs=3`, such as `anyio`/`asyncio` worker threads or interpreter teardown) is needed separately, as source code edits were out of scope here.

---

## 6. Functional, Isolation & Integrity Verification

- **API smoke suite (`http://127.0.0.1:8013`):** `/health` (`200`), `/health/ready` (`200`, `postgres="ok"`, `redis="ok"`), Tenant A and Tenant B collection CRUD + cosine search (`200`/`201`/`204`), cross-tenant collection/vector/search/delete all `404`, revoked `staging-secondary` key `401`, rate-limit headers present, recovery Redis DB `2` grew cleanly from `5` to `14` keys strictly under `vfstage:*` (`DB 0=0`, `DB 1=0`), temporary collections deleted (`vectorforge_restore_test_0898722c` back at `2/3/0/0/1`).
- **Temporary network cleanup:** Disconnected `vectorforge-postgres` from `vectorforge-recovery-postgres-net-b91e61f8` (restoring sole `vectorforge_default` endpoint `172.22.0.3` with `vectorforge-postgres`/`postgres` aliases) and removed empty `vectorforge-recovery-postgres-net-b91e61f8`.
- **Original services:** `vectorforge-api-local-staging` (`127.0.0.1:8011` `/health` `200`, `/health/ready` `200`), `vectorforge-postgres` (`vectorforge` `2/6/3/5`, `vectorforge_test` `0/0/0/0`, `vectorforge_staging` `2/3/0/0`), `vectorforge-redis` (`63c1c405c2f2`, unchanged uptime, `DB 0=911`, `DB 1=0`, `DB 2=5`, AOF healthy), and sibling AgentFlow/AsciiDoc/wine services remained untouched.

---

## 7. Remaining Production Limitations

1. Non-internal Docker bridge routing in the shared local Docker Desktop VM permits cross-bridge TCP IP reachability (`172.22.0.2:6379`) even without shared DNS.
2. Container PID `1` graceful exit after Uvicorn shutdown takes >30s and hits Docker `SIGKILL` (`137`), requiring root-cause thread/teardown debugging in a future code step.
3. Shared local Redis still lacks per-service ACLs; production requires isolated managed Redis with TLS, auth/ACLs, dedicated VPC security groups, off-site encrypted backups, and tested RPO/RTO SLAs.
