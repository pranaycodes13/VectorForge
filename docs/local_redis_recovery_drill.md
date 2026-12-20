# VectorForge — Local Staging Redis Namespace Recovery Drill (Step 15.6.9)

This document records the isolated local-staging Redis namespace persistence and restart recovery drill executed on `2026-12-14`.

> **Scope notice:** This drill validates logical namespace transfer and Redis 7 AOF reload behavior in a local staging setup. It is **not** a production disaster recovery certification and does **not** replace managed Redis provider backup/failover drills.

---

## 1. Why the Shared AOF Was Not Copied

The local `vectorforge-redis` container (`127.0.0.1:6380`, Redis `7.4.12`) shares one server instance across multiple logical databases:

- **DB 0:** Local development keys (`911` keys, `vf:*` namespace).
- **DB 1:** Automated test suite keys (`0` keys, `vftest_*` namespace).
- **DB 2:** Local staging keys (`5` keys, `vfstage:*` namespace).

Copying `/data/appendonlydir` from the shared server would mix development (`vf:*`) and staging (`vfstage:*`) data into the recovery container and could require source-side `BGREWRITEAOF` / file-level locking. To keep development and test data completely isolated, the drill left the source container and its persistence files untouched.

---

## 2. Why Only the `vfstage:` Namespace Was Recovered

- Logical DB 2 was verified read-only via `SCAN` to contain only keys starting with `vfstage:` (`5` hash keys; `0` unrelated keys).
- Exporting strictly `SCAN_ITER(match="vfstage:*")` scoped to logical DB 2 guarantees zero cross-environment leakage of `vf:*` or `vftest_*` data.

---

## 3. DUMP / RESTORE Transfer & TTL Preservation Procedure

1. **Non-blocking key discovery:** Iterated source DB 2 (`redis://127.0.0.1:6380/2`) with `SCAN_ITER` matching `vfstage:*` (never `KEYS *`) and deduplicated repeated cursor items.
2. **Per-key serialization:** Read `TYPE`, `PTTL`, and serialized `DUMP` bytes for each key without inspecting or printing raw values.
3. **TTL compensation:**
   - `PTTL == -1`: restored with TTL `0` (persistent).
   - `PTTL == -2`: skipped as expired/missing during capture.
   - `PTTL > 0`: subtracted per-key transfer elapsed milliseconds (`remaining_ms = pttl_ms - elapsed_ms`), skipping keys with `remaining_ms <= 50` ms so remaining expiry is never extended.
4. **Clean restore:** Inserted each key into an empty recovery DB 2 using `RESTORE <key> <ttl_ms> <payload>` without `REPLACE`.

---

## 4. Recovery Instance Configuration & AOF Durability Settings

An isolated disposable Redis 7 container was created using the exact local digest verified from `vectorforge-redis` (`redis@sha256:c5d34a98396a4775e223c74e929162c35c5a2182901ba26b50ade939941ce14b`):

| Setting | Value |
|---|---|
| Container | `vectorforge-redis-recovery-62c623e9` (`restart=no`, no `--rm`) |
| Persistent volume | `vectorforge-redis-recovery-data-62c623e9` mounted at `/data` |
| Isolated bridge network | `vectorforge-redis-recovery-net-62c623e9` (only the recovery container) |
| Host listener | Loopback only (`127.0.0.1:<ephemeral-port>->6379/tcp`) |
| Persistence mode | `appendonly yes`, `appendfsync everysec` (matching source `vectorforge-redis`) |
| Memory bounds | `maxmemory 32mb`, `maxmemory-policy noeviction` |

Pre-restart `BGREWRITEAOF` ran only against the disposable recovery container, producing Redis 7 multipart AOF artifacts under `/data/appendonlydir`:
- `appendonly.aof.2.base.rdb`
- `appendonly.aof.2.incr.aof`
- `appendonly.aof.manifest`

---

## 5. Restart Verification, Results, and Limitations

- **Restart procedure:** Executed `docker restart vectorforge-redis-recovery-62c623e9` (graceful restart to test AOF reload without restarting source `vectorforge-redis`).
- **Pre- vs. post-restart verification:**
  - Discovered / restored / survived keys in DB 2: `5 / 5 / 5` (`0` expired or skipped).
  - Recovery DB 0 and DB 1 remained empty (`0` keys each).
  - All `5` keys matched type (`hash`), per-key `DUMP` SHA-256 fingerprint, aggregate SHA-256 fingerprint (`f8518f0f6071c2b059e9df0512bf7bcd401507b82603f4449dd611205d96500d`), and non-extended `PTTL`.
  - Sanitized manifest written outside Git (`<external-backup-root>\redis\vf_redis_20261214T164901Z_3af9ebe6.manifest.json`) with owner-only NTFS permissions and zero Redis values, key names, tenant IDs, IP addresses, or credentials.
- **Confirmed limitations:**
  1. Source `vectorforge-redis` was intentionally not restarted and its shared AOF was not copied.
  2. `SCAN` + per-key `DUMP`/`RESTORE` is a point-in-time recovery copy rather than a globally atomic snapshot across concurrent writes.
  3. `appendfsync everysec` carries up to ~1 second of potential acknowledged-write loss in an abrupt host crash (only graceful restart was tested here, not `SIGKILL` or disk loss).
  4. This drill is not off-site disaster recovery and not a managed Redis provider restore test.

---

## 6. Inspecting Preserved Recovery Artifacts

The disposable container is stopped (`Exited (0)`) to preserve workstation memory while retaining all artifacts on the named volume and host backup directory:

```powershell
# Inspect container, volume, and isolated network metadata
docker inspect vectorforge-redis-recovery-62c623e9
docker volume inspect vectorforge-redis-recovery-data-62c623e9
docker network inspect vectorforge-redis-recovery-net-62c623e9

# Temporarily start again if manual inspection is needed (re-stop afterward)
docker start vectorforge-redis-recovery-62c623e9
docker exec vectorforge-redis-recovery-62c623e9 ls -la /data/appendonlydir
docker stop vectorforge-redis-recovery-62c623e9
```

Manifest file location:
`<external-backup-root>\redis\vf_redis_20261214T164901Z_3af9ebe6.manifest.json`

---

## 7. Differences vs. Managed Redis Recovery

In a production deployment backed by a managed Redis provider (such as ElastiCache, Azure Managed Redis, Redis Cloud, or Memorystore):
- Backups use provider-native automated RDB snapshots / continuous AOF or multi-AZ replication rather than host-driven client `DUMP`/`RESTORE`.
- Recovery restores a full dedicated instance/cluster (no shared logical DBs across environments) with encrypted off-site snapshot storage, IAM/TLS auth, private VPC networking, and tested RPO/RTO SLA validation.
