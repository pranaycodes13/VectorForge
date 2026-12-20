# VectorForge — `pgvector` Exact Search Integration & Migration Design

**Companion to:** [ADR-0001-postgresql-exact-vector-search-integration.md](adr/ADR-0001-postgresql-exact-vector-search-integration.md)  
**Date:** 2026-12-17  
**Status:** Design Specification Only (No code, migrations, or containers modified)

---

## 1. Current Production Architecture Audit Summary

### 1.1 Schema & Storage ([models.py](../backend/app/database/models.py))
- **`tenants`**: `id` (`UUID` PK), `name` (`Text`, unique), `is_active` (`Boolean`), `created_at` (`timestamptz`).
- **`api_keys`**: `id` (`UUID` PK), `tenant_id` (`UUID` FK → `tenants.id` `ON DELETE CASCADE`), `public_id` (`String(32)`, unique), `key_hash` (`String(64)` hex), `name` (`Text`), `created_at`, `expires_at`, `revoked_at`, `ix_api_keys_tenant_id`.
- **`collections`**: `id` (`UUID` PK), `tenant_id` (`UUID` FK → `tenants.id` `ON DELETE RESTRICT`), `name` (`Text`), `dimension` (`Integer > 0`), `created_at`, `uq_collections_tenant_id_name (tenant_id, name)`.
- **`vectors`**: `id` (`UUID` PK), `collection_id` (`UUID` FK → `collections.id` `ON DELETE CASCADE`), `vector_id` (`Text`), `values` (`ARRAY(DOUBLE_PRECISION)`), `metadata` (`JSONB`, default `'{}'`), `created_at`, `uq_vectors_collection_id_vector_id (collection_id, vector_id)`, `ix_vectors_collection_id`.
- **Alembic Head:** `04e499ce2ac0` (`295b639a96e3` → `93118411375d` → `04e499ce2ac0`).

### 1.2 Supported Public Search Contract ([search.py](../backend/app/api/schemas/search.py), [search.py route](../backend/app/api/routes/search.py))
- Endpoint: `POST /collections/{collection_name}/search`
- `SearchMetric`: `Literal["cosine", "euclidean", "manhattan"]` (default `"cosine"`).
- `k`: integer `1 <= k <= 1000` (default `5`).
- `batch_size`: integer `1 <= batch_size <= 5000` (default `1000`).
- Cross-tenant behavior: Missing or foreign collections raise `CollectionNotFoundError` → HTTP `404`.
- Invalid dimensions / unsupported metric / zero-vector cosine / non-finite input → HTTP `422`.

---

## 2. Selected Future Architecture (Option A — Conditional)

```mermaid
flowchart LR
    Client["API Client (Bearer Key)"] --> Auth["Auth Dep (Short-lived PG Session)"]
    Auth --> RL["Redis Rate Limiter (Tenant / Key / Search)"]
    RL --> Route["POST /collections/{name}/search"]
    Route --> Svc["VectorSearchService (Validate query, k, metric)"]
    Svc --> Tx["Single PG Session: BEGIN ISOLATION LEVEL REPEATABLE READ"]
    Tx --> Own["1. Verify Tenant Owns Collection & Match Dimension"]
    Own --> Exact["2. Exact Top-K SQL: <=> / <-> / <+> + COLLATE 'C' LIMIT k"]
    Exact --> Hydrate["3. Same-Snapshot Metadata Hydration (winners JOIN / WHERE vector_id IN)"]
    Hydrate --> Resp["Close Session -> Return Ordered SearchResponse"]
```

### Variable-Dimension Column Strategy
- VectorForge allows arbitrary positive integer `collections.dimension` across collections sharing one `vectors` table.
- Read-only verification on `pgvector 1.0.0` confirmed **untyped `vector` (no `(D)` typmod)** executes `<=>`, `<->`, `<+>` and accepts at least `16,000` dimensions.
- Application-level + PostgreSQL trigger/check constraint (`vector_dims(embedding) > 0` and repository enforcement matching `collections.dimension`) replaces `coalesce(array_length(values, 1), 0) > 0` without fracturing `vectors` into per-dimension tables.
- Optional API dimension ceiling (e.g. `<= 16000` for exact `vector`) should be documented explicitly at the schema layer before migration.

---

## 3. `Float32` Application Contract & Edge-Case Validation

`pgvector` `vector` stores IEEE-754 single-precision `float32` (~7 significant decimal digits, smallest normal `~1.175e-38`, largest finite `~3.4028235e38`).

| Boundary / Condition | Current `float64` Behavior | Observed `pgvector 1.0.0` (`vector`) Behavior | Required Pre-DB Application Contract |
|---|---|---|---|
| Finite normal values (`~1e-15` to `~1e15`) | Exact `float64` | Quantized to `float32` (`<= 7.411e-08` cosine delta in Step 15.6.16B) | Accept `float64` JSON inputs, explicitly document `float32` persistence & `GET` precision |
| Non-finite (`NaN`, `+Inf`, `-Inf`) | Rejected at Pydantic / `Vector` (`422`) | Rejected by PostgreSQL `vector` (`DataError`) | Preserve strict Pydantic + domain rejection (`422`) |
| Exact zero vector (`[0,...,0]`) at **insert** | Allowed (`Vector` only checks finite); rejected later on `cosine` search | Stored cleanly; `<->` and `<+>` valid, `<=>` returns `NaN` | Keep insert rule for L2/L1 compatibility **only if** DB `cosine` query filters/checks zero vectors (`NULLIF` or vector `is_zero` metadata flag) **OR** reject zero vectors at search via pre-check/case guard so `<=>` never returns `NaN` |
| Underflow to `float32` zero (`1e-200`, `< ~1.4e-45`) | Preserved cleanly in `float64` (cosine scales by `max_abs`) | Collapses to `0.0` in `float32`; `<=>` returns `NaN` | Detect nonzero `float64` input collapsing to all-zero `float32` (`max(abs(np.float32(x))) == 0.0`) → reject with `VectorValidationError` (`422`) |
| Magnitude overflow (`> FLT_MAX` or `L2/L1` intermediate sum `> ~3.4e38`) | Supported up to `~1e308` | Cast fails or `[3.4e38] <-> [-3.4e38]` returns `Infinity` | Reject components exceeding safe `float32` bounds (`> FLT_MAX`, and enforce metric-safe magnitude check / finite distance check raising `VectorValidationError` / `422` if PostgreSQL returns non-finite distance) |
| Raw magnitude preservation | No auto-normalization on write | Stored unnormalized `float32` | **Do NOT normalize on insert** (normalization alters `euclidean` and `manhattan` distances) |

**Error Contract:** All validation failures continue returning HTTP `422 Unprocessable Content` with sanitized `{"detail": ...}`, preserving existing exception handler semantics ([errors.py](../backend/app/api/errors.py)). Never let `NaN` or `Infinity` reach API JSON serialization.

---

## 4. Metric Compatibility Matrix (`pgvector 1.0.0`)

Verified directly against `pgvector 1.0.0` `pg_operator` and `pg_opclass`:

| VectorForge Metric | `pgvector` Operator | PG Underlying Function | Return Type | HNSW Opclass | IVFFlat Opclass | Parity Status |
|---|---|---|---|---|---|---|
| `cosine` | `<=>` | `cosine_distance(vector, vector)` | `double precision` | `vector_cosine_ops` | `vector_cosine_ops` | Tested in Step 15.6.16B (`Recall = 1.0`, `0` rank flips on A1–B3 & tie fixture; `NaN` guard needed for zero vectors) |
| `euclidean` | `<->` | `l2_distance(vector, vector)` | `double precision` | `vector_l2_ops` | `vector_l2_ops` | Operator & zero-vector (`sqrt(2)`) verified; **full benchmark & float32 parity test required before cutover**; overflow to `Infinity` near `FLT_MAX` observed |
| `manhattan` | `<+>` | `l1_distance(vector, vector)` | `double precision` | `vector_l1_ops` | *None in 1.0.0* | Operator & zero-vector (`2`) verified; **full benchmark & float32 parity test required before cutover**; overflow to `Infinity` near `FLT_MAX` observed |

*Tie-breaking note:* All SQL queries must append `, vector_id COLLATE "C" ASC` to `ORDER BY` so deterministic tie resolution matches Python `str` code-point ordering regardless of database default collation.

---

## 5. Tenant Isolation, Transaction Snapshot & Metadata Hydration Design

### 5.1 Tenant Authorization Boundary
- Tenant UUID (`authenticated_tenant.tenant_id`) originates strictly from `AuthService` verifying the Bearer key hash ([auth_service.py](../backend/app/services/auth_service.py)) inside its own short-lived closed session.
- Within the search session (`REPEATABLE READ`), collection ownership is verified against `collections.tenant_id == :tenant_id` AND `collections.name == :collection_name` before returning results; foreign or absent collections raise `CollectionNotFoundError` (`404`).
- The vector search SQL filters strictly by resolved `collection_id` (plus optional `JOIN collections` on `tenant_id` for defense-in-depth). PostgreSQL Row-Level Security (`RLS`) is unnecessary overhead while a single backend DB role handles pooled connections cleanly, though `collections.tenant_id` scoping remains mandatory in repository SQL.

### 5.2 Parameterized Search + Hydration Pattern (Same `REPEATABLE READ` Snapshot)

Compare two same-transaction execution strategies inside `BEGIN ISOLATION LEVEL REPEATABLE READ`:

- **Strategy 1 (Recommended Default — Two-Step Same-Snapshot Hydration or CTE):**
  Step 1 selects only Top-K `(id, vector_id, distance)` ordered by `(embedding <op> :query::vector) ASC, vector_id COLLATE "C" ASC LIMIT :k` inside the collection, avoiding TOAST decompression of unused `metadata` JSONB blobs during full collection scans. Step 2 (or an outer `JOIN` in a single CTE statement) fetches `metadata` only for the `<= K` winning UUID primary keys (`vectors.id = ANY(:winner_pk_ids)`).
- **Single CTE Form (1 Round-Trip, Winner-Only JSONB Fetch):**

```sql
-- Example conceptual parameterized query inside REPEATABLE READ transaction
-- (operator <op> is selected via validated whitelist: '<=>', '<->', or '<+>')
WITH topk AS (
    SELECT
        v.id AS row_pk,
        v.vector_id,
        (v.embedding <=> CAST(:query_vec AS vector)) AS distance
    FROM vectors AS v
    JOIN collections AS c ON c.id = v.collection_id
    WHERE c.id = :collection_id
      AND c.tenant_id = :tenant_id
    ORDER BY
        (v.embedding <=> CAST(:query_vec AS vector)) ASC,
        v.vector_id COLLATE "C" ASC
    LIMIT :k
)
SELECT
    t.vector_id,
    t.distance,
    v.metadata
FROM topk AS t
JOIN vectors AS v ON v.id = t.row_pk
ORDER BY t.distance ASC, t.vector_id COLLATE "C" ASC;
```

- **Why CTE / Two-Step beats inline `SELECT v.metadata ... LIMIT k`:** Scanning `v.metadata` directly in the inner `Sort` heap increases `top-N heapsort` memory width (forcing external temp disk sorts when `metadata` JSONB is large), whereas sorting `(row_pk, vector_id, distance)` keeps the inner heap compact (`~26 kB`) and fetches `v.metadata` strictly `K` times inside the exact same `REPEATABLE READ` snapshot (protecting against concurrent `DELETE` or `UPDATE` skew).
- **Zero-Vector Safety in Cosine SQL:** If zero vectors remain storable for L2/L1 collections, either store a boolean `is_zero_norm` column checked via partial pre-check `SELECT EXISTS (SELECT 1 FROM vectors WHERE collection_id = :cid AND is_zero_norm)` inside the `REPEATABLE READ` snapshot before running `<=>`, or inspect `WHERE NOT isfinite(distance)` on returned/evaluated rows. Checking `vector_norm(embedding) = 0` or validating finite distances before returning guarantees `422` semantics matching current `VectorSearchService` without returning `NaN`.

---

## 6. PostgreSQL Deployment, Collation & Extension Strategy

1. **Image Transition:** `postgres:17-alpine` lacks `pgvector` binaries. Rather than compiling custom extensions on Alpine without reproducibility guarantees, **Route 1 + Route 2 (Controlled Cluster Migration to an Immutable Digest-Pinned `pgvector` PostgreSQL 17 Image, e.g., `pgvector/pgvector:1.0.0-pg17@sha256:5b07d56d9dff59b4dcfa6bb385f1870c9c4a2f30389bab4444e8d361e0739061`)** is preferred.
2. **Volume & Locale Rule (Critical):** Because `postgres:17-alpine` uses **musl** `libc` while `pgvector/pgvector:1.0.0-pg17` uses **Debian GNU/Linux (`glibc`)**, **do NOT mount an existing Alpine PGDATA volume directly into a Debian container** (collation index corruption risk on B-tree text indexes!). Instead, provision a clean volume and migrate via `pg_dump --format=custom` + `pg_restore` (or logical dump/restore), plus explicit `COLLATE "C"` on sorted text keys (`vector_id`).
3. **Extension Provisioning:** Run `CREATE EXTENSION IF NOT EXISTS vector;` in an explicit prerequisite migration or provisioning script as a sufficiently privileged admin role before runtime app access; the runtime role remains non-superuser.

---

## 7. Staged Alembic & Data Migration Plan (Zero Execution Now)

- **Phase 0 (Pre-Migration Baseline):** Run `backup_postgres.py` (`pg_dump --format=custom`) + SHA-256 manifest + verified isolated restore drill; record row counts and `float64` canonical SHA-256 vector checksums per collection. **Preserve this archive throughout cutover as the exact `float64` rollback point.**
- **Phase 1 (Infrastructure Preparation):** Provision `pgvector`-capable PG 17 container on clean volume; verify `pgvector 1.0.0`; restore pre-migration backup into isolated test instance and validate `verify_postgres_backup.py`.
- **Phase 2 (Additive Schema Migration):** Alembic adds nullable `embedding vector` column alongside `values double precision[]`, keeping original column untouched.
- **Phase 3 (Bounded Backfill & Validation):** Stream rows in bounded batches (`250–500`) using keyset cursor checkpointing; reject/quarantine non-float32-representable values (`1e-200` underflow / overflow) beforehand; verify `COUNT(*)`, `vector_dims(embedding) = collections.dimension`, finite checks, and quantization manifest checksums.
- **Phase 4 (Parity Verification):** Execute full test suite (`cosine`, `euclidean`, `manhattan`), tenant-isolation suite, metadata hydration, and HTTP benchmark against restored staging copy.
- **Phase 5 (Cutover):** Brief write-quiescence / maintenance window; final delta sync; Alembic switches `embedding` `NOT NULL` + `CHECK (vector_dims(embedding) > 0)` and deploys new app version reading/writing `embedding`. Keep `values` read-only / backup-preserved until soak sign-off before a separate drop-column migration.
- **Phase 6 (Rollback):**
  - *Before `values` drop:* Revert app binary + search read path back to `values`.
  - *After `values` drop:* Casting `vector` (`float32`) back to `double precision[]` **cannot recover lost `float64` mantissa bits**; exact `float64` restoration requires restoring from the Phase 0 custom-format backup archive (losing post-cutover writes unless dual-logged).

---

## 8. Backup, Restore & Disaster Recovery Compatibility

- `backend/scripts/backup_postgres.py` (`pg_dump --format=custom`) naturally exports `CREATE EXTENSION IF NOT EXISTS vector` and `vector` column data in custom archives.
- **Required Recovery Invariants:**
  1. Every recovery host/container running [verify_postgres_backup.py](../backend/scripts/verify_postgres_backup.py) **must** use the same `pgvector`-capable PostgreSQL 17 image; otherwise `pg_restore` fails on unknown type `vector`.
  2. `pg_restore --single-transaction` requires either pre-installed `vector` extension in `public` or a restore connection role permitted to execute `CREATE EXTENSION vector` cleanly.
  3. Existing pre-pgvector `float64` custom backups (`alembic <= 04e499ce2ac0`) remain cleanly restorable into the `pgvector`-capable PostgreSQL 17 server because standard `double precision[]` tables do not depend on `vector`.
  4. Verify post-restore extension health (`SELECT extversion FROM pg_extension WHERE extname = 'vector'`), table set, `alembic_version`, and row/checksum invariants in recovery drills.

---

## 9. Future ANN Compatibility (`HNSW` / `IVFFlat`)

Once exact `pgvector` storage is canonical:
- **Variable Dimension Constraint:** PostgreSQL ANN indexes (`hnsw`, `ivfflat`) require fixed-dimension `vector(D)` expression/typmod definitions — an untyped `vector` column cannot be indexed globally across mixed dimensions (`16`, `128`, `384`, `768`) in a single ANN index.
- **Upgrade Pattern Without Re-Architecting Tables:** Later milestones can add **collection/dimension-scoped partial expression indexes**, e.g. `ON vectors USING hnsw ((embedding::vector(768)) vector_cosine_ops) WHERE collection_id = ...` (or partition large collections), remembering:
  - `HNSW` supports `cosine`, `l2`, and `l1` (`vector_l1_ops` verified in `pgvector 1.0.0`), while `IVFFlat` lacks `l1`.
  - Documented `pgvector` `vector` HNSW index cap is `2,000` dimensions (vs `4,000` for `halfvec`), whereas exact unindexed search already supports `<= 16,000` dimensions.
  - Filtered ANN queries (`WHERE collection_id = ...`) risk post-filter recall degradation unless indexes are partial per collection or iterative/oversampled (`ef_search`). **No ANN index should be introduced until exact scan latency exceeds acceptable SLOs (~50 ms+ p50).**
