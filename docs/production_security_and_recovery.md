# VectorForge Production Operational Security & Recovery Runbook

This document covers credential lifecycle administration, pre-authentication IP rate limiting, trusted reverse-proxy configuration, and PostgreSQL/Redis backup and recovery procedures.

---

## 1. Tenant & API-Key Administration CLI

Administrative lifecycle controls are implemented in [manage_tenant.py](../backend/scripts/manage_tenant.py) and must **not** be exposed as public HTTP routes. All commands use explicit `DATABASE_URL` configuration (without fallback defaults), run inside explicit transactions, emit sanitized structured logs (`vectorforge.admin`), and never display raw API keys or SHA-256 secret hashes.

Run commands from `backend/`:

- **List safe key metadata:**
  ```powershell
  python -m scripts.manage_tenant list-keys --tenant-name <TENANT_NAME>
  ```
- **Preview or revoke an API key:**
  ```powershell
  python -m scripts.manage_tenant revoke-key --tenant-name <TENANT_NAME> --public-id <32_HEX_ID> --dry-run
  python -m scripts.manage_tenant revoke-key --tenant-name <TENANT_NAME> --public-id <32_HEX_ID> --confirm
  ```
  Revocation sets `revoked_at`, preserves the row for auditability, is idempotent on repeat calls, and immediately invalidates authentication. Keys belonging to another tenant cannot be revoked under the wrong tenant name.
- **Disable or re-enable a tenant:**
  ```powershell
  python -m scripts.manage_tenant disable-tenant --tenant-name <TENANT_NAME> --confirm
  python -m scripts.manage_tenant enable-tenant --tenant-name <TENANT_NAME> --confirm
  ```
  Disabling a tenant sets `tenants.is_active = false` without deleting collections, vectors, or API-key rows, causing all valid keys for that tenant to fail with `HTTP 403`. Re-enabling a tenant allows only active, non-revoked, non-expired keys to authenticate again; previously revoked or expired keys remain invalid.

---

## 2. Pre-Authentication IP Rate Limiting

Before API-key authentication queries PostgreSQL, `PreAuthRateLimitMiddleware` enforces an atomic Redis Lua token bucket per client IP:

- **Execution order:** `TrustedHostMiddleware` (outermost) → `RequestTracingMiddleware` → `RequestMetricsMiddleware` → `CORSMiddleware` (if enabled) → `PreAuthRateLimitMiddleware` → FastAPI routing & `get_current_tenant` → `get_rate_limited_tenant` (post-auth tenant/key buckets and usage accounting).
- **Exempt paths:** Only `/health`, `/health/ready`, and `/metrics` bypass pre-auth limiting so health probes and internal Prometheus scrapes remain available during Redis/PostgreSQL incidents.
- **Abuse & outage handling:**
  - Exhausted buckets return `HTTP 429` with `Retry-After` and `X-RateLimit-*` headers without touching PostgreSQL or incrementing authenticated tenant usage.
  - Redis unavailability fails closed with `HTTP 503` without proceeding to PostgreSQL API-key lookup.
- **Tuning variables:**
  - `VECTORFORGE_PREAUTH_RATE_LIMIT_CAPACITY` (initial conservative default: `300`)
  - `VECTORFORGE_PREAUTH_RATE_LIMIT_REFILL_PER_SECOND` (initial conservative default: `5.0`)
  These are starting defaults, not universal production limits; raise them if many legitimate tenants share a single NAT gateway or corporate egress IP.

---

## 3. Client-IP Privacy & Trusted Reverse-Proxy Allowlisting

### HMAC-Based IP Privacy
Raw client IP addresses are never stored in Redis keys, Prometheus metric labels, or application logs. Keys take the form `<key_prefix>:preauth:ip:<hmac_sha256_hex>` keyed by `VECTORFORGE_PREAUTH_IP_HASH_SECRET`:

- Required in `staging` and `production` (`>= 32` bytes, high entropy, non-placeholder).
- Must remain completely separate from `DATABASE_URL` passwords, Redis passwords, and tenant API keys.
- Generate with:
  ```bash
  python -c "import secrets; print(secrets.token_urlsafe(32))"
  ```
- **Secret rotation:** Changing `VECTORFORGE_PREAUTH_IP_HASH_SECRET` moves new rate-limit checks into a fresh HMAC namespace while prior pre-auth buckets age out automatically by Redis TTL.

### Trusted Proxy CIDR Configuration
Both Uvicorn (`FORWARDED_ALLOW_IPS` in Uvicorn `0.56.0`) and `PreAuthRateLimitMiddleware` (`VECTORFORGE_TRUSTED_PROXY_CIDRS`) enforce strict forwarded-header trust:

- Wildcard `*` and unvalidated CIDRs are rejected.
- Direct/untrusted peers cannot spoof identity with `X-Forwarded-For`, `X-Real-IP`, or `Forwarded`; the ASGI peer address is used instead.
- When a peer matches `VECTORFORGE_TRUSTED_PROXY_CIDRS`, `X-Forwarded-For` is evaluated right-to-left to select the rightmost untrusted client IP.
- **Pre-deployment subnet confirmation:** Do **not** guess the Caddy bridge subnet before deployment. Create/inspect the target deployment network (`docker network inspect <network_name>`), confirm the actual proxy subnet/address, and populate both `VECTORFORGE_TRUSTED_PROXY_CIDRS` and `FORWARDED_ALLOW_IPS` with that confirmed CIDR before starting the production stack.

---

## 4. PostgreSQL Backup & Integrity Verification

### Creating Backups
[backup_postgres.py](../backend/scripts/backup_postgres.py) creates custom-format logical archives via `pg_dump`:

- Requires explicit `VECTORFORGE_BACKUP_DATABASE_URL` (never falls back to `DATABASE_URL`, `TEST_DATABASE_URL`, or localhost).
- Passes passwords strictly via child `PGPASSWORD` environment variable (`PGSSLMODE` when present) and never on CLI flags or manifests.
- Writes atomically to a hidden `.tmp` file before renaming to `<backup_id>.dump`, refusing to overwrite existing files, never deleting previous backups, and cleaning up partial files on failure.
- Records a sanitized JSON manifest (`<backup_id>.manifest.json`) with `backup_id`, UTC timestamp, `file_size_bytes`, SHA-256 checksum, `pg_dump` version, sanitized `host:port/database`, and Alembic revision.

```powershell
# Example (use dedicated backup output directory outside source trees)
python -m scripts.backup_postgres --output-dir C:\secure\vectorforge-backups
```

### Backup Encryption, Storage Security & Governance
- Store archives outside repository directories (`backups/`, `*.dump`, `*.manifest.json` are gitignored).
- Encrypt backup volumes/object storage at rest (e.g., KMS-managed SSE or filesystem encryption), restrict directory permissions to dedicated backup operators, and restrict access to `VECTORFORGE_BACKUP_DATABASE_URL`.
- **RPO / RTO targets:** Target Recovery Point Objective (RPO) and Recovery Time Objective (RTO) thresholds remain **awaiting infrastructure-owner approval** alongside backup scheduling frequency and offsite retention policies.

### Verifying Archive Integrity & Safe Restore Drills
[verify_postgres_backup.py](../backend/scripts/verify_postgres_backup.py) validates backup manifests, file sizes, SHA-256 checksums, and non-destructive `pg_restore --list` contents:

```powershell
python -m scripts.verify_postgres_backup --archive C:\secure\vectorforge-backups\<backup_id>.dump
```

Optional restore verification requires explicit `--restore --confirm-restore-target <db>` and `VECTORFORGE_RESTORE_TEST_DATABASE_URL` targeting a pre-created, empty database matching `vectorforge_restore_test_<suffix>`:

- Refuses `vectorforge`, `vectorforge_test`, `agentflow*`, `asciidoc*`, `postgres`, `template0`/`template1`, or any URL matching `DATABASE_URL` / `TEST_DATABASE_URL`.
- Refuses non-empty target databases and never passes `--clean` or `--create` to `pg_restore`.
- **Status note:** Until executed against a provisioned isolated target database, full restore verification remains `NOT VERIFIED`.

### Controlled PostgreSQL Recovery Runbook
1. Select a candidate backup archive and manifest.
2. Verify SHA-256 checksum and `pg_restore --list` output cleanly.
3. Provision a separate empty target database (`vectorforge_restore_test_<suffix>` or dedicated recovery instance).
4. Execute `verify_postgres_backup.py --restore` into that separate target (never overwrite an existing active DB).
5. Verify restored schema tables, indexes, ownership/privileges, Alembic revision (`04e499ce2ac0`), and sample collection/vector/tenant counts.
6. Run read/write connectivity checks from a staging/verification API process against the restored database.
7. Obtain explicit operator approval before any `DATABASE_URL` cutover.
8. Preserve the previous database until post-cutover verification is accepted.

---

## 5. Redis Persistence & Recovery Runbook

### Data Classification & Security Implications
VectorForge Redis stores distributed rate-limit buckets (`*:rl:*`, `*:preauth:ip:*`) and daily tenant/API-key usage counters (`*:usage:*`). PostgreSQL remains the sole source of truth for tenants, API-key hashes, revocation/expiry, collections, and vectors:

- Restoring an older Redis snapshot may temporarily reset or shift token-bucket refill states and yield stale daily usage counters.
- Stale or missing Redis state never overrides PostgreSQL authentication, revocation, or tenant authorization.
- Redis unavailability must continue to fail closed (`HTTP 503`) for both pre-auth and authenticated rate-limit checks.

### Local / Self-Hosted Redis Configuration (`docker-compose.yml`)
Verified settings for `vectorforge-redis`:

- Pinned image `redis:7-alpine@sha256:c5d34a98396a4775e223c74e929162c35c5a2182901ba26b50ade939941ce14b`
- `--appendonly yes` with dedicated named volume `vectorforge_redis_data:/data`
- `--maxmemory 128mb` and `--maxmemory-policy noeviction` (preventing silent eviction of rate-limit state; tune `appendfsync everysec` vs `always` according to durability/latency needs)

**Safe local recovery precautions:**
- Monitor `aof_last_bgrewrite_status`, `aof_last_write_status`, and `used_memory` metrics (`vectorforge_redis_up`, `vectorforge_redis_memory_used_bytes`).
- **Never** copy live AOF/RDB files directly while Redis is actively writing to `/data`.
- Test restoring backups into a separate Redis container/volume, verify `PING`, key counts, and memory headroom before reconfiguring `VECTORFORGE_REDIS_URL`.

### External Managed Production Redis Guidance
Because the production Compose stack relies on an external managed Redis service whose provider has **not yet been selected**, provider-specific steps remain outstanding and provider restore recovery is **not yet verified**. Required managed-provider capabilities before production launch:

1. **Encryption in transit:** Mandatory TLS (`rediss://...`).
2. **Access control:** Strong ACL credentials dedicated solely to VectorForge.
3. **Persistence & durability:** AOF/snapshot durability enabled with `noeviction` policy.
4. **Backup/PITR & retention:** Automated snapshots with documented retention matching approved RPO/RTO targets.
5. **Isolated recovery verification:** Provider restore tested into a **separate** Redis instance prior to any cutover.
6. **Observability:** Provider alerts configured for persistence failures, memory saturation, and connection saturation.
