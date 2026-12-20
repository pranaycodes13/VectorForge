# VectorForge PostgreSQL + `pgvector` Application Integration (Step 15.6.20)

**Date:** 2026-12-18  
**Milestone:** VectorForge Step 15.6.20 — Application Integration, Alembic Migration, Numeric Contract Enforcement, and Exact Database-Side Search  
**Alembic Revision:** `7f3c2a9b41e0` (`down_revision = "04e499ce2ac0"`)  
**Target Environment:** Isolated DR cluster `vectorforge-pgvector-dr-rehearsal` (`pgvector/pgvector:1.0.0-pg17`, digest `sha256:5b07d56d9dff59b4dcfa6bb385f1870c9c4a2f30389bab4444e8d361e0739061`, `127.0.0.1:5437`) + isolated Redis `vectorforge-redis-integration` (`redis:7-alpine`, `127.0.0.1:6381`).  
**Primary / Legacy Infrastructure:** `vectorforge-postgres` (`127.0.0.1:5435`), `vectorforge-redis` (`127.0.0.1:6380`), `vectorforge-api-local-staging` (`Exited (255)`), `vectorforge-pgvector-experiment` (`127.0.0.1:5436`), and all Step 15.6.19 rehearsal databases/archives remained **untouched**.

---

## 1. Architecture & Code Changes Implemented

### 1.1 Approved `Float32` Numeric Contract ([numeric_contract.py](../backend/app/core/numeric_contract.py))
- `VECTOR_MAX_DIM = 16000` enforced across [collections.py](../backend/app/api/schemas/collections.py), [vectors.py](../backend/app/api/schemas/vectors.py), [search.py](../backend/app/api/schemas/search.py), [repository.py](../backend/app/storage/repository.py), and database `CHECK` constraint `ck_collections_collections_dimension_max`.
- `quantize_float32_values(...)`:
  - Rejects booleans, non-real/non-finite (`NaN`, `±Inf`), empty vectors, `dim > 16000`, and `float32` overflow (`422`).
  - Enforces **strict component underflow**: any nonzero input component whose `float32` representation rounds to `0.0` (e.g., `1e-50`, `1e-200`, `<= 0.5 * FLT_TRUE_MIN`) is rejected (`422`); exact `0.0` / `-0.0` is normalized to `+0.0`.
  - Quantizes inputs via `np.float32` prior to SQL serialization, eliminating PostgreSQL `strtof` decimal halfway drift.
  - Enforces dimension-aware upper bound $M_D = 0.25 \sqrt{\text{FLT\_MAX} / D}$ and nonzero cosine lower norm guard $\max_i |x_i| \ge \sqrt{\text{FLT\_MIN}} \approx 1.0842022 \times 10^{-19}$.
  - Preserves exact zero-vector insertion and `euclidean`/`manhattan` zero-vector search while rejecting zero query vectors under `cosine` (`422`).
- [VectorService](../backend/app/services/vector_service.py) returns the persisted `float32`-quantized `Vector` objects on `POST /vectors` and `POST /vectors/batch`, and [CanonicalFloat32Vector](../backend/app/database/models.py) decodes `pgvector` text/binary values using IEEE-754 `np.float32` parsing so `POST` and `GET /vectors/{id}` match identically (`0.10000000149011612`, `3.1415927410125732`, etc.).

### 1.2 Alembic Migration & ORM Schema ([models.py](../backend/app/database/models.py), [7f3c2a9b41e0_migrate_vectors_to_pgvector.py](../backend/alembic/versions/7f3c2a9b41e0_migrate_vectors_to_pgvector.py))
- Pinned `pgvector==0.5.1` in [backend/requirements.prod.txt](../backend/requirements.prod.txt) and [requirements.txt](../requirements.txt).
- **Pre-DDL Safety Check:** `upgrade()` streams all `collections` and `vectors` in bounded batches (`yield_per=500`) and validates every existing row against the `float32` contract before running any DDL, aborting with row/collection context on any violation.
- Installs `CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public`, converts `vectors.values` via `values::real[]::vector`, alters `vectors.vector_id` to `TEXT COLLATE "C"` (rebuilding `uq_vectors_collection_id_vector_id` with `C` collation), replaces `ck_vectors_vectors_values_non_empty` with `vector_dims(values) > 0`, and adds `ck_collections_collections_dimension_max` (`dimension <= 16000`).
- **No ANN indexes (`HNSW` / `IVFFlat`)** are created.
- `downgrade()` converts `values` back to `double precision[]` (`values::real[]::double precision[]`) and `vector_id` back to `"default"` collation cleanly; exact pre-`float32` recovery relies on preserved pre-migration `pg_dump` archives.

### 1.3 PostgreSQL-Side Exact Search ([repository.py](../backend/app/storage/repository.py), [search_service.py](../backend/app/services/search_service.py))
- `VectorSearchService.search(...)` opens a `REPEATABLE READ` transaction before querying, verifies tenant-scoped collection ownership (`404` boundary) and dimension match (`422`), and delegates to `VectorRepository.search_vectors(...)`.
- For `metric == "cosine"`, `search_vectors(...)` executes a same-snapshot zero-candidate check (`vector_norm(values) = 0`) inside the `REPEATABLE READ` transaction (`422` if present).
- Executes a single parameterized Top-K CTE (`<=>` cosine, `<->` euclidean, `<+>` manhattan) ordered by `(distance ASC, vector_id COLLATE "C" ASC) LIMIT k`, joining `vectors` on primary key `id` exclusively for the `<= k` winners to hydrate `metadata` JSONB as immutable `MappingProxyType`.
- Validates `math.isfinite(distance)` on every returned row (`validate_finite_search_distance`) before returning results (`422` on non-finite).

---

## 2. Isolated Migration, Backup & Least-Privilege Verification

All databases were provisioned on `vectorforge-pgvector-dr-rehearsal` (`127.0.0.1:5437`), with backups stored externally in `<external-backup-root>\pgvector-integration-20261218`:

| Database | Pre-Migration State (`04e499ce2ac0`) | Post-Migration State (`7f3c2a9b41e0`) | Verification Result |
|---|---|---|---|
| `vectorforge_restore_test_int_app` | `2` tenants, `6` API keys, `3` collections, `5` vectors | `2` tenants, `6` API keys, `3` collections, `5` vectors | `alembic check` `rc=0`; pre- & post-migration `backup_postgres.py` + `verify_postgres_backup.py --restore` **`VERIFIED` (`rc=0`)** (`vf_pg_20261218T205128Z_1826abcb.dump`) |
| `vectorforge_restore_test_int_bmk` | `1` tenant, `4` API keys, `7` collections, `22,008` vectors | `1` tenant, `4` API keys, `7` collections, `22,008` vectors | `alembic check` `rc=0`; pre-migration backup verified; `0` rows rejected |
| `vectorforge_restore_test_int_pytest` | Empty test DB | `7f3c2a9b41e0` (`alembic check` `rc=0`) | Upgrade/downgrade/re-upgrade verified cleanly |

- Runtime role `vectorforge_integration_app` verified `NOSUPERUSER`, `NOCREATEDB`, `NOCREATEROLE`, `NOINHERIT`, DDL `ALTER TABLE` denied (`InsufficientPrivilege`), and used for all `22,008`-vector service checks and live HTTP API traffic.

---

## 3. Verification Summary

### 3.1 Automated Test Suite & Linter
- **`ruff check .` (inside `backend/`):** `All checks passed!` (`0` errors).
- **`pytest tests/unit tests/integration tests/api -q`:** **`635 passed, 0 failed`** (`71.98s`) against isolated `vectorforge_restore_test_int_pytest` (`127.0.0.1:5437`) and `vectorforge-redis-integration` (`127.0.0.1:6381/1`), including:
  - [test_numeric_contract.py](../backend/tests/unit/test_numeric_contract.py): `VECTOR_MAX_DIM`, $M_D$ across `1..16000`, strict underflow, $\sqrt{\text{FLT\_MIN}}$ guard, ties-to-even, zero-vector semantics, finite-distance guard.
  - [test_pgvector_migration_and_search.py](../backend/tests/integration/test_pgvector_migration_and_search.py): full upgrade/downgrade/re-upgrade cycle, pre-DDL abort on `1e-200`, real PostgreSQL `REPEATABLE READ` concurrent zero-vector snapshot test, `COLLATE "C"` Unicode/emoji tie-breaking, and CTE/LIMIT SQL inspection.
  - [test_float32_contract_api.py](../backend/tests/api/test_float32_contract_api.py): end-to-end HTTP `422` and `GET`/`POST` `float32` round-trip enforcement.

### 3.2 `22,008`-Vector Exact Oracle Parity & Query Plans (`vectorforge_restore_test_int_bmk`)
- Tested via `VectorSearchService.search` (`vectorforge_integration_app`, `REPEATABLE READ`) against an independent `float32`-quantized NumPy oracle (`FIXED_SEED = 20261215`) across all `7` collections (`22,008` vectors), all `3` metrics (`cosine`, `euclidean`, `manhattan`), `K = 10` and `K = 50`, plus `bench_tie_fixture`:
  - **`120 / 120` query runs (`24 / 24` scenario/metric/K cells) + `24 / 24` tie checks matched exact rank order (`Recall = 1.0`).**
  - Observed `max_abs_diff`: `<= 5.544e-08` (`cosine`), `<= 3.516e-06` (`euclidean`), `<= 1.337e-04` (`manhattan` at `D=768`).
- **`EXPLAIN (ANALYZE, BUFFERS)` plans:**
  - `bench_a3_10k_128` (`10,000 × 128`): `Bitmap Index Scan (ix_vectors_collection_id)` -> `Bitmap Heap Scan` (`10,000` rows evaluated exhaustively) -> `Sort (top-N heapsort, 27 kB Memory)` -> `Limit (10)` -> `Nested Loop Index Scan (pk_vectors, 10 loops)` -> `Incremental Sort`. Execution time: **`7.311 ms`**, `0` shared reads (`984` buffer hits), `0` temp blocks.
  - `bench_b3_2k_768` (`2,000 × 768`): Identical exhaustive scan + `top-N heapsort` + PK winner hydration. Execution time: **`8.247 ms`**, `0` shared reads (`6,479` buffer hits).

---

## 4. End-to-End Application & HTTP API Benchmark (`127.0.0.1:8015`)

Measured on `vectorforge_restore_test_int_bmk` (`vectorforge_integration_app`) with isolated Redis (`127.0.0.1:6381/2`, prefix `vfint_20261218`, cleaned via `SCAN` after run). Notice `429` rate limiting was also confirmed active during initial default-limit runs before configuring high benchmark token buckets for throughput measurements.

### 4.1 Sequential Search Latency (`cosine`, `K = 10`, 25 measured queries after 3 warmups)

| Scenario | Dataset | Step 15.6.13 Baseline p50 | Step 15.6.15 Vectorized p50 | Step 15.6.20 `VectorSearchService` p50 | Step 15.6.20 Full HTTP API p50 (p95 / QPS) | API Speedup vs 15.6.13 / 15.6.15 |
|---|---|---:|---:|---:|---:|---:|
| **A1** | `1,000 × 128` | `408.042 ms` | `187.558 ms` | `18.795 ms` | **`33.022 ms`** (`34.736 ms` / `30.28 QPS`) | **12.4× / 5.7×** |
| **B1** | `2,000 × 128` | `834.987 ms` | `335.662 ms` | `19.444 ms` | **`32.275 ms`** (`43.636 ms` / `28.88 QPS`) | **25.9× / 10.4×** |
| **A2** | `5,000 × 128` | `2,018.093 ms` | `844.097 ms` | `26.825 ms` | **`41.534 ms`** (`45.161 ms` / `23.76 QPS`) | **48.6× / 20.3×** |
| **A3** | `10,000 × 128` | `4,053.754 ms` | `1,646.356 ms` | `31.070 ms` | **`43.641 ms`** (`57.607 ms` / `21.17 QPS`) | **92.9× / 37.7×** |
| **B2** | `2,000 × 384` | `3,930.693 ms` | `1,164.881 ms` | `21.768 ms` | **`36.588 ms`** (`44.325 ms` / `26.52 QPS`) | **107.4× / 31.8×** |
| **B3** | `2,000 × 768` | `4,717.033 ms` | `1,956.717 ms` | `34.041 ms` | **`50.541 ms`** (`56.921 ms` / `18.86 QPS`) | **93.3× / 38.7×** |

### 4.2 Additional HTTP API Workloads & Concurrency

| Workload | Metric | `K` | Concurrency | p50 | p95 | Throughput (QPS) |
|---|---|---:|---:|---:|---:|---:|
| `10,000 × 128` (`A3`) | `cosine` | `50` | `1` | `46.892 ms` | `58.851 ms` | `20.55` |
| `10,000 × 128` (`A3`) | `euclidean` | `10` | `1` | `36.210 ms` | `42.408 ms` | `23.82` |
| `10,000 × 128` (`A3`) | `manhattan` | `10` | `1` | `38.611 ms` | `58.556 ms` | `21.95` |
| `2,000 × 768` (`B3`) | `cosine` | `50` | `1` | `54.142 ms` | `77.653 ms` | `16.10` |
| `2,000 × 768` (`B3`) | `euclidean` | `10` | `1` | `41.820 ms` | `43.600 ms` | `24.09` |
| `2,000 × 768` (`B3`) | `manhattan` | `10` | `1` | `40.573 ms` | `41.353 ms` | `24.81` |
| `10,000 × 128` (`A3`) | `cosine` | `10` | `2` | `56.367 ms` | `88.281 ms` | `24.33` |
| `10,000 × 128` (`A3`) | `cosine` | `10` | `4` | `101.480 ms` | `123.121 ms` | `28.94` |
| `2,000 × 768` (`B3`) | `cosine` | `10` | `2` | `78.312 ms` | `99.912 ms` | `19.23` |
| `2,000 × 768` (`B3`) | `cosine` | `10` | `4` | `127.977 ms` | `160.904 ms` | `23.60` |

### 4.3 Container Resource Snapshot (`docker stats`)
- `vectorforge-pgvector-dr-rehearsal`: **`155.9 MiB / 512 MiB` (`30.44%`)**
- `vectorforge-redis-integration`: **`4.082 MiB / 128 MiB` (`3.19%`)**
- Live E2E HTTP suite (`15/15` checks: `/health`, `/health/ready`, `/metrics`, `401`, cross-tenant `404`, `POST /collections`, `POST /vectors`, `POST /vectors/batch`, `GET /vectors/{id}` `float32`, `POST /search` across all 3 metrics, zero-vector `422` cosine / `200` L2 & L1, invalid contract `422`, `DELETE /vectors/{id}`, `DELETE /collections/{name}`) passed cleanly on `127.0.0.1:8015`.

---

## 5. Rollback & Cutover Posture
- Primary `vectorforge-postgres` (`postgres:17-alpine`), `vectorforge-redis`, and `vectorforge-api-local-staging` remain untouched until an explicit production/staging cluster cutover milestone is authorized.
- Pre-cutover custom `pg_dump` archives (`vf_pg_20261218T163152Z_ae13932a.dump`, `vf_pg_20261218T163220Z_9ec2dada.dump`, plus Step 15.6.20 pre-migration snapshots `vf_pg_20261218T193436Z_25f7bb6a.dump`, `vf_pg_20261218T193452Z_b58d8d70.dump`) preserve full historical `float64` precision for rollback.
