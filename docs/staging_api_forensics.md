# VectorForge Step 15.6.14 — Original Staging API Exit Forensic Report

## 1. Investigation Scope and Read-Only Guarantee

This investigation examined why the local staging API container (`vectorforge-api-local-staging`, expected on `127.0.0.1:8011`) was observed in `Exited (255)` state prior to the Step 15.6.13 benchmark.

**Read-only guarantee:** No containers were started, stopped, restarted, recreated, or modified; no images were rebuilt or pulled; no Compose commands were executed; no environment files, database rows, Redis keys, or application source files were altered. Only read-only inspection commands and this new report file were executed/created.

---

## 2. Exact Container Identity

| Field | Observed Value |
|---|---|
| **Container Name** | `/vectorforge-api-local-staging` |
| **Container ID** | `e1925cf8b3d2d838bb7df408bcf6fe318c1f811897f6ac033b3bb637277794b0` |
| **Image Tag** | `vectorforge-api:local-staging` |
| **Image ID** | `sha256:e228ac1b53a574bb1289e7f7b17a2699d9f99bd0d0e5e83b2e23052e986ab10e` |
| **Compose Project / Service** | `vectorforge-local-staging` / `api` (Compose v5.4.0) |

---

## 3. Exit Code and Timestamps

| Event | UTC Timestamp | Local Time (`IST`, UTC+05:30) |
|---|---|---|
| **Created** | `2026-12-14T15:41:06.791515758Z` | `2026-12-14 21:11:06.791` |
| **StartedAt** | `2026-12-14T15:41:12.720888343Z` | `2026-12-14 21:11:12.720` |
| **Last Application Log** | `2026-12-14T21:52:14.244481029Z` | `2026-12-15 03:22:14.244` |
| **FinishedAt** | `2026-12-15T12:49:15.680695145Z` | `2026-12-15 18:19:15.680` |
| **ExitCode** | `255` | — |

---

## 4. Docker Container State & HostConfig

*(Note: `Config.Env` was explicitly excluded and never printed or stored.)*

| Field | Observed Value |
|---|---|
| **State.Status** | `exited` (`Running: false`, `Paused: false`, `Restarting: false`) |
| **State.ExitCode** | `255` |
| **State.OOMKilled** | `false` |
| **State.Dead** | `false` |
| **State.Error** | `""` (empty) |
| **State.Pid** | `0` |
| **RestartCount** | `0` |
| **State.Health** | `Status: "starting"`, `FailingStreak: 0`, `Log: []` |
| **Config.User** | `10001:10001` |
| **Config.WorkingDir** | `/app` |
| **Config.Entrypoint** | `null` |
| **Config.Cmd** | `["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8010", "--workers", "1", "--no-access-log", "--proxy-headers"]` |
| **Config.StopSignal** | `null` (default `SIGTERM`) |
| **HostConfig.RestartPolicy** | `{"Name": "no", "MaximumRetryCount": 0}` |
| **HostConfig.StopTimeout** | `null` |
| **HostConfig.Memory** | `536870912` (`512 MiB`) |
| **HostConfig.PortBindings** | `{"8010/tcp": [{"HostIp": "127.0.0.1", "HostPort": "8011"}]}` |
| **Mounts** | `[]` |
| **Network Membership** | `vectorforge_default` (`deb90aedb595d1e4719336dbe07b4a97050184d623f7a95f2cf1b0c0d7616c8c`, driver `bridge`), aliases `["vectorforge-api-local-staging", "api"]`, endpoints detached (`IPAddress: ""`) |
| **Labels (non-secret)** | `com.docker.compose.project=vectorforge-local-staging`, `service=api`, `container-number=1`, `oneoff=False`, `config_files=.../docker-compose.local-staging.yml`, `environment_file=.../.env.local-staging`, `com.docker.compose.image=sha256:6dc2923dc7f995721fb775b3d7f77662ae3f734f6383432477a31009d3a4823c` |

---

## 5. Docker Event Evidence and Retention Limitations

- Querying `docker events --since "2026-12-14T15:00:00Z" --until "2026-12-17T14:50:00Z" --filter "container=e1925cf8b3d2..."` returned **no events**.
- **Retention limitation:** Docker Engine stores daemon events in an in-memory ring buffer that is cleared whenever `dockerd` / Docker Desktop restarts. Current `docker events` output only contains events starting after the most recent Docker Engine startup on `2026-12-17T13:18:32Z` (`18:48:32 IST`).
- Consequently, historical `start`, `die`, `stop`, `kill`, `oom`, or `health_status` daemon events from `2026-12-14`–`2026-12-15` are not retained by the Docker daemon.

---

## 6. Application Log Findings

Full container log inspection (`docker logs --timestamps vectorforge-api-local-staging`, **817 total lines**):

- **Startup sequence (UTC `2026-12-14T15:41:35Z`):**
  - `2026-12-14T15:41:35.739677229Z INFO:     Started server process [7]`
  - `2026-12-14T15:41:35.739724532Z INFO:     Waiting for application startup.`
  - `2026-12-14T15:41:35.875070958Z INFO:     Application startup complete.`
  - `2026-12-14T15:41:35.875590996Z INFO:     Uvicorn running on http://0.0.0.0:8010 (Press CTRL+C to quit)`
- **Operational traffic & healthchecks:**
  - Initial `/health` (`200`), `/health/ready` (`200`), `/collections` (`401`/`200`/`201`) completed normally, followed by periodic 30-second Docker healthcheck `GET /health` `200` requests for 6 hours 10 minutes.
- **Errors / Exceptions / Shutdown messages:**
  - **0** occurrences of `Traceback`, `ERROR`, `CRITICAL`, `Application startup failed`, `Application shutdown`, `Shutting down`, `Finished server process`, database connection errors, Redis connection errors, or signal-handling errors.
  - Note: Structured `lifecycle.*` logs from [shutdown_diagnostics.py](../backend/app/core/shutdown_diagnostics.py) do not appear because `vectorforge-api:local-staging` (`2026-12-14T13:27:37Z`) was built prior to the Step 15.6.12 hardening image (`vectorforge-api:recovery-hardening-15-6-12`, built `2026-12-15 01:21:50 +05:30 IST`).
- **Last emitted log line (abrupt termination):**
  - `2026-12-14T21:52:14.244481029Z {"timestamp": "2026-12-14T21:52:14.243Z", "level": "INFO", "logger": "vectorforge.http", "event": "http.request.completed", "request_id": "fc48829c-c877-438e-a161-0880412a8402", "method": "GET", "route": "/health", "status_code": 200, "duration_ms": 1.38}`
  - Logs end abruptly with zero shutdown sequence.

---

## 7. Image and Startup Configuration Comparison

- **Container `.Image`:** `sha256:e228ac1b53a574bb1289e7f7b17a2699d9f99bd0d0e5e83b2e23052e986ab10e`
- **Current `vectorforge-api:local-staging` image ID:** `sha256:e228ac1b53a574bb1289e7f7b17a2699d9f99bd0d0e5e83b2e23052e986ab10e` (Created `2026-12-14T13:27:37.062048103Z`, `linux/amd64`, base `python:3.13.9-slim`, user `10001:10001`, workdir `/app`).
- **Conclusion:** The container uses the exact current `vectorforge-api:local-staging` image; the tag has not moved and the image was not replaced after container creation. (The Compose label `com.docker.compose.image=sha256:6dc2923dc...` records the OCI index digest, while `.Image` stores the resolved platform config digest.)
- **Startup configuration alignment:** Container `Cmd` (`--no-access-log --no-proxy-headers`), `User` (`10001:10001`), `Memory` (`512m`), `RestartPolicy` (`no`), and port binding (`127.0.0.1:8011->8010/tcp`) match [docker-compose.local-staging.yml](../docker-compose.local-staging.yml).

---

## 8. Windows Listener and Port Status

- `netstat -ano | Select-String ":8011"` → no active TCP listener or socket entries.
- `Get-NetTCPConnection -LocalPort 8011` → no TCP connections or listeners bound.
- Endpoint probes:
  - `GET http://127.0.0.1:8011/health` → `httpx.ConnectError: [WinError 10061] No connection could be made because the target machine actively refused it`
  - `GET http://127.0.0.1:8011/health/ready` → `httpx.ConnectError: [WinError 10061] No connection could be made because the target machine actively refused it`

---

## 9. PostgreSQL Health and Staging Database Integrity

- **Container:** `vectorforge-postgres` (`fb9485aad1bc85638802ffaf1fbd6b887af1198367d4fbfcbea5d37a63159f0b`)
- **State:** `running` (`healthy`), `RestartCount: 0`, current `StartedAt: 2026-12-17T13:18:33.044586539Z` (prior `FinishedAt: 2026-12-17T13:18:23.644727678Z`).
- **`pg_isready`:** `/run/postgresql:5432 - accepting connections`.
- **Read-only transaction check on `vectorforge_staging`** (using existing `vectorforge_staging_app` role inside `BEGIN READ ONLY`):
  - `alembic_revision`: `04e499ce2ac0`
  - `tenants`: `2`
  - `api_keys`: `3`
  - `collections`: `0`
  - `vectors`: `0`

---

## 10. Redis Health and Staging Namespace Integrity

- **Container:** `vectorforge-redis` (`63c1c405c2f2b081b4f3cea954d3163c7721f42641850701ba3b19cb5b8d20bf`)
- **State:** `running` (`healthy`), `RestartCount: 0`, current `StartedAt: 2026-12-17T13:18:32.825240949Z` (prior `FinishedAt: 2026-12-17T13:18:23.60261698Z`).
- **PING:** `PONG`
- **Server / Persistence:** `redis_version: 7.4.12`, `uptime_in_seconds: 5723`, `appendonly: yes`.
- **DB 2 & `vfstage:*` namespace:** `DBSIZE` = `5`; `SCAN` with pattern `vfstage:*` returned `5` matching keys (values/TTLs untouched).

---

## 11. Correlation Analysis (Host, Docker Desktop, and Container Timeline)

Cross-referencing container logs, container inspect timestamps, Docker Desktop host logs (`%LOCALAPPDATA%\Docker\log\host\electron-2026-12-15.log`), and Windows System Event Logs establishes an exact match:

1. **`2026-12-14T15:41:12Z` (`21:11:12 IST`):** `vectorforge-api-local-staging` started and served healthy traffic & `/health` checks continuously for ~6h10m.
2. **`2026-12-14T21:52:11Z` (`2026-12-15 03:22:11 IST`):** Windows System Event Log (`Event ID 1074`, `User32`) recorded: *"The process Explorer.EXE has initiated the power off of computer <host-machine> on behalf of user <host-owner> for the following reason: Other (Unplanned)"*.
3. **`2026-12-14T21:52:14.244Z` (`2026-12-15 03:22:14 IST`):** Last log line emitted by `vectorforge-api-local-staging` (`GET /health` `200`, `1.38 ms`), 3 seconds after OS power-off initiation.
4. **`2026-12-14T21:52:29Z` (`2026-12-15 03:22:29 IST`):** Windows `IsolatedUserMode` (`Event ID 2`) stopped during OS shutdown. The host remained powered off for ~14h53m; Docker Desktop / WSL2 terminated without `dockerd` recording a graceful container exit or shutdown log inside the container.
5. **`2026-12-15T12:45:51.500Z` (`2026-12-15 18:15:52 IST`):** Windows booted (`Event ID 12`, `Kernel-General`).
6. **`2026-12-15T12:47:47.314Z` (`2026-12-15 18:17:47 IST`):** Docker Desktop launched (`electron-2026-12-15.log`).
7. **`2026-12-15T12:49:15.680Z` (`2026-12-15 18:19:15 IST`):** During Docker Engine (`dockerd`) startup (18 seconds before Electron UI connected to `/events` at `12:49:34.129Z`), `dockerd` reconciled the interrupted container state. Because `RestartPolicy.Name` is `"no"` (unlike `vectorforge-postgres` and `vectorforge-redis` which use `unless-stopped`), `vectorforge-api-local-staging` was marked `exited` with `ExitCode: 255` and `FinishedAt: 2026-12-15T12:49:15.680695145Z` rather than restarted.

**Ruled out:**
- Application crash / unhandled exception: 0 error/traceback logs; healthy 200 OK up to OS shutdown.
- Docker OOM kill: `OOMKilled: false`.
- Graceful `docker stop`: no uvicorn `Shutting down` logs and `ExitCode` is `255` (not `0`/`143`).
- Database/Redis dependency failure: no connection/timeout errors in API logs; both dependencies remain healthy and intact.

---

## 12. Git and Source Integrity

- Branch `master` currently has no commits (`No commits yet on master`); workspace files from prior milestones remain untracked/staged as observed before this investigation.
- No application source files, Dockerfiles, Compose files, or environment files were modified by this investigation; only `docs/staging_api_forensics.md` was created.

---

## 13. Root-Cause Classification

- **Primary Classification:** **D. Confirmed infrastructure failure** (Host OS power-off / abrupt Docker Desktop WSL2 engine termination followed by daemon startup reconciliation under `restart: "no"`).
- **Confidence Level:** **High** (corroborated to the exact second across Windows System Event Logs, container application logs, Docker Desktop Electron logs, and container `FinishedAt`).

---

## 14. Supporting & Missing Evidence

- **Supporting Evidence:**
  - Windows `Event ID 1074` (`2026-12-14T21:52:11Z`) and `Event ID 2` (`2026-12-14T21:52:29Z`) matching abrupt container log cutoff at `2026-12-14T21:52:14.244Z` with zero application errors or shutdown messages.
  - Windows `Event ID 12` boot (`2026-12-15T12:45:51Z`) and Docker Desktop startup (`12:47:47Z`–`12:49:34Z`) bracketing container `FinishedAt` (`2026-12-15T12:49:15.680Z`) with `ExitCode: 255`, `OOMKilled: false`, `Health.Status: "starting"`, and `RestartPolicy: "no"`.
- **Missing Evidence (Explicitly Noted):**
  - Historical `docker events` from `2026-12-14`–`2026-12-15` (cleared from Docker daemon's in-memory buffer across daemon restarts).
  - Rotated `com.docker.backend.exe.log` / `vm/init.log` files from `2026-12-15` (overwritten by `2026-12-17` logs).

---

## 15. Recommended Next Action

When ready to resume local staging validation (after explicit approval):

1. Start only the staging API service cleanly with:
   ```powershell
   docker compose --env-file .env.local-staging -f docker-compose.local-staging.yml up -d --no-build
   ```
2. Verify `http://127.0.0.1:8011/health` and `http://127.0.0.1:8011/health/ready` return `200 OK`.
3. Optionally, if the local staging image is later rebuilt from the Step 15.6.12 codebase, `shutdown_diagnostics` lifecycle logs will provide explicit process startup/shutdown markers on future runs. Note that `restart: "no"` in [docker-compose.local-staging.yml](../docker-compose.local-staging.yml) is intentional for controlled local rehearsal, meaning any host reboot will leave `vectorforge-api-local-staging` stopped until started manually.
