# VectorForge — End-to-End Local Staging Recovery Rehearsal (Step 15.6.10)

This report documents the isolated end-to-end recovery rehearsal validating that VectorForge's recovered PostgreSQL database and recovered Redis namespace jointly support live application requests through a separate recovery API container.

> **Scope notice:** This exercise validates local staging disaster-recovery mechanics on a single Windows workstation. It is **not** a production disaster recovery certification or managed multi-AZ failover test.

---

## 1. Recovery Architecture

```text
Host Loopback HTTP (127.0.0.1:8012)
  └─► vectorforge-api-local-recovery (vectorforge-api:local-staging, UID 10001, RO rootfs, 1 Uvicorn worker)
        ├─[vectorforge_default]────────────────────► vectorforge-postgres:5432 / vectorforge_restore_test_0898722c (role: vectorforge_recovery_app)
        └─[vectorforge-redis-recovery-net-62c623e9]► vectorforge-redis-recovery-62c623e9:6379 / DB 2 (prefix: vfstage)
```

Original staging (`127.0.0.1:8011` -> `vectorforge_staging` + `vectorforge-redis:6379/2`), development (`vectorforge`, Redis DB `0`), test (`vectorforge_test`, Redis DB `1`), and sibling projects remained completely running and untouched.

---

## 2. Source and Recovery Infrastructure Identifiers

| Component | Original / Source | Recovery Rehearsal Target |
|---|---|---|
| API container | `vectorforge-api-local-staging` (`127.0.0.1:8011`) | `vectorforge-api-local-recovery` (`127.0.0.1:8012`) |
| API image | `vectorforge-api:local-staging` (`sha256:e228ac1b53a5`) | `vectorforge-api:local-staging` (`sha256:e228ac1b53a5`) |
| PostgreSQL instance | `vectorforge-postgres` (`127.0.0.1:5435`) | `vectorforge-postgres:5432` (via `vectorforge_default`) |
| PostgreSQL database | `vectorforge_staging` | `vectorforge_restore_test_0898722c` |
| PostgreSQL runtime role | `vectorforge_staging_app` | `vectorforge_recovery_app` |
| Redis instance | `vectorforge-redis` (`127.0.0.1:6380`) | `vectorforge-redis-recovery-62c623e9` (`:6379`) |
| Redis volume | `vectorforge_redis_data` | `vectorforge-redis-recovery-data-62c623e9` |
| Redis network | `vectorforge_default` | `vectorforge-redis-recovery-net-62c623e9` |
| Redis logical DB / prefix | DB `2` / `vfstage` | DB `2` / `vfstage` |

---

## 3. PostgreSQL Recovery Database Verification

- Verified `vectorforge_restore_test_0898722c` at Alembic revision `04e499ce2ac0`.
- Initial recovered baseline before API traffic: `tenants=2` (both active), `api_keys=3` (`staging-primary` active, `staging-secondary` revoked, `staging-secondary-active` active), `collections=0`, `vectors=0`, `alembic_version=1`.

---

## 4. Redis Recovery Volume & Namespace Verification

- Started `vectorforge-redis-recovery-62c623e9` (`Redis 7.4.12`) backed by `vectorforge-redis-recovery-data-62c623e9` at `/data` with `appendonly=yes`, `appendfsync=everysec`, `maxmemory=32mb`, `maxmemory-policy=noeviction`.
- Pre-API inspection confirmed DB `0` = `0`, DB `1` = `0`, DB `2` = `5` keys (100% under `vfstage:*`), and healthy AOF status (`aof_enabled=1`, `aof_last_write_status=ok`).

---

## 5. Dedicated Recovery Runtime Role & Permissions

Created least-privilege role `vectorforge_recovery_app` (`LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS NOINHERIT CONNECTION LIMIT 4`, zero role memberships, zero object ownership) with privileges granted solely inside `vectorforge_restore_test_0898722c`:

- Database `vectorforge_restore_test_0898722c`: `CONNECT`
- Schema `public`: `USAGE`
- `tenants`, `api_keys`: `SELECT` only
- `collections`, `vectors`: `SELECT, INSERT, DELETE`
- `alembic_version`, `vectorforge`, `vectorforge_test`, `vectorforge_staging`: zero table privileges (`False`). No `UPDATE`, `CREATE`, or `ALL PRIVILEGES` granted.

---

## 6. Recovery Environment Configuration Approach

- Created gitignored `.env.local-recovery` (`1394` bytes, owner-only NTFS ACL) from `.env.local-staging` without modifying `.env.local-staging`.
- Pointed `DATABASE_URL` to `vectorforge-postgres:5432/vectorforge_restore_test_0898722c` using `vectorforge_recovery_app`.
- Pointed `VECTORFORGE_REDIS_URL` to `redis://vectorforge-redis-recovery-62c623e9:6379/2` with `VECTORFORGE_REDIS_KEY_PREFIX=vfstage`.
- Generated a new independent recovery-only `VECTORFORGE_PREAUTH_IP_HASH_SECRET` (`>= 32` random bytes); zero references to `vectorforge-redis:6379`, `127.0.0.1:6380`, or `vectorforge_staging`.

---

## 7. Recovery API Container Security Settings

- Created `vectorforge-api-local-recovery` from existing `vectorforge-api:local-staging` (`--pull=never`) without rebuilding.
- Runtime identity `10001:10001`, `--read-only` root filesystem with `/tmp` `tmpfs` (`rw,noexec,nosuid,size=64m`), `--cap-drop ALL`, `no-new-privileges:true`, `--memory 512m`, `--restart no`, `--workers 1 --no-access-log --no-proxy-headers`, loopback port `127.0.0.1:8012:8010`.
- Attached `vectorforge-redis-recovery-net-62c623e9` prior to startup alongside `vectorforge_default`.

---

## 8. Health and Readiness Results (`http://127.0.0.1:8012`)

- `GET /health` -> `200` (`{"status": "ok", "service": "vectorforge"}`)
- `GET /health/ready` -> `200` (`{"status": "ready", "checks": {"postgres": "ok", "redis": "ok"}}`)
- Docker container healthcheck reported `healthy`; Windows TCP listener bound solely to `127.0.0.1:8012`.

---

## 9. Authenticated Tenant A and Tenant B Operation Results

- **Tenant A (`staging-primary`):** Collection list (`200`), create (`201`), vector add (`201`), vector get (`200`), cosine search (`200`, `rec-vec-a`, distance `0.001382`), collection delete (`204`), post-delete check (`404`).
- **Tenant B (`staging-secondary-active`):** Collection list (`200`), create (`201`), vector add (`201`), cosine search (`200`, `rec-vec-b`), collection delete (`204`), post-delete check (`404`).

---

## 10. Cross-Tenant Isolation Results

Using two 3D smoke collections holding the shared vector identifier `rec-shared-001`:
- Own collection/vector reads returned `200` for each tenant with preserved metadata.
- Cross-tenant collection `GET`, vector `GET`, `POST /search`, and `DELETE` all returned non-enumerating `404` in both directions.
- Owning collections and vectors remained intact until deleted by their own tenants.

---

## 11. Revoked Credential Test Result

- Authenticated `GET /collections` with Tenant B's historical revoked key (`staging-secondary`) returned **`401`** against the recovered API, confirming restored `revoked_at` enforcement.
- Both restored tenants remained active (`is_active=True`).

---

## 12. Rate Limiting and Usage Integration Observations

- Authenticated responses returned expected headers (`x-ratelimit-limit: 120` / `remaining: 119` on list; `30` / `29` on search).
- Recovery Redis DB `2` key count naturally increased from `5` (`vfstage:usage`: `5`) to `14` (`vfstage:usage`: `5`, `vfstage:rl`: `8`, `vfstage:preauth`: `1`), with 100% of keys under `vfstage:*` and DB `0`/`1` empty (`0`).
- `aof_enabled=1` and `aof_last_write_status=ok` remained healthy throughout.

---

## 13. Database Cleanup and Final Record Counts

All temporary smoke collections and vectors were deleted; final read-only inspection confirmed:
- `vectorforge_restore_test_0898722c`: `tenants=2`, `api_keys=3`, `collections=0`, `vectors=0`, `alembic_version=1` (`04e499ce2ac0`), tenant activation and key revocation states unchanged.

---

## 14. Original Infrastructure Integrity Results

- `vectorforge-api-local-staging` (`127.0.0.1:8011`): untouched, `/health` -> `200`, `/health/ready` -> `200`.
- `vectorforge-postgres`: `vectorforge` (`2/6/3/5`), `vectorforge_test` (`0/0/0/0`), `vectorforge_staging` (`2/3/0/0`) unchanged.
- `vectorforge-redis` (`63c1c405c2f2`): unchanged uptime (`StartedAt=2026-12-14T13:03:12.70090608Z`), DB `0` = `911`, DB `1` = `0`, DB `2` = `5` (`vfstage:*`), healthy AOF.
- AgentFlow, AsciiDoc, and wine classification containers remained untouched.

---

## 15. Limitations & Unresolved Production Requirements

1. Attaching `vectorforge_default` so the recovery API can reach `vectorforge-postgres:5432` also gives the container network reachability to `vectorforge-redis:6379`, though configuration strictly targeted `vectorforge-redis-recovery-62c623e9:6379/2`.
2. This local rehearsal uses `appendfsync=everysec` and logical `DUMP`/`RESTORE` rather than managed PostgreSQL PITR / managed Redis cluster failover with TLS and IAM auth.
3. Off-site encrypted backups and formal RPO/RTO SLA testing remain outstanding before production deployment.
