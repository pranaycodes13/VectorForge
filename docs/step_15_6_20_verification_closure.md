# Step 15.6.20.1 — Verification Closure Audit Report

**Date:** 2026-12-19  
**Scope:** Independent verification and evidence closure for Step 15.6.20 (`pgvector` application integration, Alembic revision `7f3c2a9b41e0`, `float32` numeric contract, and PostgreSQL-side exact search).  
**Target Isolated Infrastructure:** `vectorforge-pgvector-dr-rehearsal` (`pgvector/pgvector:1.0.0-pg17`, digest `sha256:5b07d56d9dff59b4dcfa6bb385f1870c9c4a2f30389bab4444e8d361e0739061`, `127.0.0.1:5437`) and `vectorforge-redis-integration` (`redis:7-alpine`, `127.0.0.1:6381`).  

---

## A. Overall Verdict

**VERDICT: `PASS`**

All mandatory Step 15.6.20 acceptance gates passed against the final working tree on isolated DR PostgreSQL (`127.0.0.1:5437`) and isolated integration Redis (`127.0.0.1:6381`) without modifying source code to force passes, altering original `vectorforge-postgres` (`127.0.0.1:5435`), altering original `vectorforge-redis` (`127.0.0.1:6380`), restarting `vectorforge-api-local-staging`, or disturbing Step 15.6.19 / 15.6.20 backup archives.

---

## B. Exact Final Test-Suite Results After Ruff Cleanup

Executed from `<repo-root>\backend` with `TEST_DATABASE_URL` targeting `127.0.0.1:5437/vectorforge_restore_test_int_pytest`, `TEST_REDIS_URL=redis://127.0.0.1:6381/1`, `VECTORFORGE_DB_STATEMENT_TIMEOUT_MS=120000`, and `DATABASE_URL` unset (no `--continue-on-collection-errors`, no `--ignore`, no test-skipping filters):

| Check | Exact Command | Exit Code | Duration | Count / Outcome |
|---|---|---:|---:|---|
| Unit Suite | `python -m pytest tests/unit -q --tb=short` | `0` | `10.97s` | **`412 passed`** (`1` FastAPI/Starlette `httpx2` deprecation warning) |
| Integration Suite | `python -m pytest tests/integration -q --tb=short` | `0` | `19.23s` | **`69 passed`** |
| API Suite | `python -m pytest tests/api -v --tb=short` | `0` | `56.36s` | **`154 passed`** (`1` FastAPI/Starlette `httpx2` deprecation warning) |
| **Combined Pytest Total** | *(Unit + Integration + API)* | **`0`** | **`86.56s`** | **`635 passed, 0 failed, 0 skipped`** |
| Linter (`Ruff`) | `python -m ruff check .` | `0` | — | **`All checks passed!`** (`0` errors) |
| Dependency Integrity | `python -m pip check` | `0` | — | **`No broken requirements found.`** |

*Audit note on type-checking and build checks:* No `pyproject.toml`, `mypy`, or `pyright` configuration exists in the repository; therefore no static type-checker was configured to run. [backend/Dockerfile](../backend/Dockerfile) installs [backend/requirements.prod.txt](../backend/requirements.prod.txt) (which pins `pgvector==0.5.1`) and runs `pip check`; a Docker image rebuild was not executed in this audit to keep workstation RAM headroom bounded.

---

## C. `REPEATABLE READ` Concurrency Evidence

Verified against actual [VectorSearchService.search](../backend/app/services/search_service.py#L152-L334) and [VectorRepository.search_vectors](../backend/app/storage/repository.py#L535-L645) on PostgreSQL `17.12` (`127.0.0.1:5437/vectorforge_restore_test_int_pytest`) using two independent database connections (`vectorforge_integration_app`):

- **Connection / Transaction A (`VectorSearchService`):** Backend PID `866`, PostgreSQL `txid_current() = 3932`, `SHOW transaction_isolation = 'repeatable read'`, MVCC snapshot `pg_current_snapshot() = 3932:3932:`.
- **Snapshot Timing:** `session.connection(execution_options={"isolation_level": "REPEATABLE READ"})` followed by `repo.get_collection("rr_zero_proof")` established Transaction A's snapshot (`3932:3932:`) **prior** to the cosine zero-candidate check.
- **Zero-Candidate Check SQL Executed by Tx A:**
  ```sql
  SELECT 1 FROM vectors
  WHERE vectors.collection_id = %(collection_id_1)s::UUID
    AND vector_norm(vectors.values) = %(vector_norm_1)s::INTEGER
  LIMIT %(param_1)s::INTEGER
  ```
  Result in Tx A: `0` rows (`has_zero is None`).
- **Concurrent Connection / Transaction B (Independent `psycopg` session):** Backend PID `867`, `txid_current() = 3933`, committed `zero_concurrent` (`[0,0]::vector`, `{"origin": "tx_b"}`) **after** Tx A's zero-candidate check and **before** Tx A's Top-K CTE query.
- **Tx A Top-K CTE Execution:** Ran under identical snapshot `pg_current_snapshot() = 3932:3932:`, returned `['v1', 'v2']` (`zero_concurrent` invisible; zero `NaN` produced), and committed cleanly.

---

## D. Zero-Vector Concurrent Insertion Evidence

Observed 10-step concurrency sequence from the live proof above (including `uvicorn` bound strictly to `127.0.0.1:8015`):

1. Tx A started at `REPEATABLE READ` (`txid = 3932`).
2. Tx A executed `FROM collections` lookup and established snapshot `3932:3932:`.
3. Tx A checked `vector_norm(vectors.values) = 0 LIMIT 1` (`0` rows found).
4. Independent Tx B (`pid = 867`, `txid = 3933`) inserted `zero_concurrent` (`[0,0]`) into `rr_zero_proof` and committed.
5. Tx A executed its Top-K cosine CTE under snapshot `3932:3932:`.
6. Tx A returned `['v1', 'v2']` without seeing `zero_concurrent`.
7. Tx A committed.
8. A new `VectorSearchService.search` transaction (`txid = 3934`) saw `zero_concurrent` and raised `VectorValidationError("Cosine distance is undefined for zero vectors")`.
9. Live HTTP `POST /collections/rr_zero_proof/search` (`{"query": [1.0, 0.0], "k": 5, "metric": "cosine"}`) returned **HTTP `422`** with `{"detail": "Cosine distance is undefined for zero vectors"}`.
10. Live HTTP `POST /collections/rr_zero_proof/search` with `query = [0.0, 0.0]` returned **HTTP `200`** for both `"euclidean"` and `"manhattan"`, each ranking `zero_concurrent` first with `distance = 0.0` and `metadata = {"origin": "tx_b"}`.

---

## E. Migration Upgrade, Downgrade, and Re-Upgrade Results

Executed on a newly restored disposable database **`vectorforge_restore_test_migdrill_20261219b`** (restored from preserved Step 15.6.19 archive `vf_pg_20261218T163152Z_ae13932a.dump`, `verify_postgres_backup.py --restore` `rc=0`), leaving existing integration databases (`int_app`, `int_bmk`) untouched:

| Phase | Command | Exit Code | Alembic Rev | `vector` Ext | `vectors.values` Type | `vectors.vector_id` Collation | Constraints / Indexes | Counts `(T, K, C, V)` | Canonical Metadata SHA-256 |
|---|---|---:|---|---|---|---|---|---|---|
| Restored Baseline | `verify_postgres_backup --restore` | `0` | `04e499ce2ac0` | None | `double precision[]` | `default` | `20` / `11` btree | `(2, 6, 3, 5)` | `c51a0638...e225d` |
| Upgrade #1 | `alembic upgrade 7f3c2a9b41e0` + `check` | `0` / `0` | `7f3c2a9b41e0` | `1.0.0` | `vector` | `C` | `21` / `11` btree (`0` ANN) | `(2, 6, 3, 5)` | `c51a0638...e225d` |
| Downgrade | `alembic downgrade 04e499ce2ac0` | `0` | `04e499ce2ac0` | `1.0.0` *(kept)* | `double precision[]` | `default` | `20` / `11` btree | `(2, 6, 3, 5)` | `c51a0638...e225d` |
| Re-Upgrade #2 | `alembic upgrade 7f3c2a9b41e0` + `check` | `0` / `0` | `7f3c2a9b41e0` | `1.0.0` | `vector` | `C` | `21` / `11` btree (`0` ANN) | `(2, 6, 3, 5)` | `c51a0638...e225d` |

- Post-re-upgrade live `VectorSearchService.search("demo-documents", ..., metric="cosine")` succeeded and returned `2` results (`top_id = "doc-002"`).
- **Downgrade precision note:** `migdrill` after `downgrade 04e499ce2ac0` had `float32_values_sha256 = 83c95f7c63cb225f4d3b6d9a1abea2d36077facfb7c02f2f78f920580fe45f98`, while its `raw_float64_values_sha256` was `82752779f26142bca49f52cd2cacf39c1323a247565518cb81a3f69292104670` (the widened `float32` values cast to `float64`), confirming downgrade does **not** recover discarded pre-migration `float64` mantissa bits.

---

## F. Exact `Float64` Archive Recovery Result

Restored the preserved pre-migration archive `vf_pg_20261218T163152Z_ae13932a.dump` into a separate fresh disposable database **`vectorforge_restore_test_f64rec_20261219b`** via `verify_postgres_backup.py --restore` (`rc=0`, `VERIFIED`) and compared read-only against original `vectorforge` (`127.0.0.1:5435`):

| Property | Original `vectorforge` (`5435`, Read-Only) | Restored `vectorforge_restore_test_f64rec_20261219b` (`5437`) | Match |
|---|---|---|---|
| Alembic Revision | `04e499ce2ac0` | `04e499ce2ac0` | Exact |
| `vectors.values` Type | `double precision[]` | `double precision[]` | Exact |
| Counts `(Tenants, Keys, Cols, Vecs)` | `(2, 6, 3, 5)` | `(2, 6, 3, 5)` | Exact |
| `tenants_sha256` | `56b597b6df097ce863363229c345acf69a8268e2948bf15f6ff887dafae1d3a5` | `56b597b6df097ce863363229c345acf69a8268e2948bf15f6ff887dafae1d3a5` | Exact |
| `api_keys_sha256` | `5958db492552393a6e11aac7947fc5eb94d89128594c19d76cd219b08b49f0ee` | `5958db492552393a6e11aac7947fc5eb94d89128594c19d76cd219b08b49f0ee` | Exact |
| `collections_sha256` | `8c0c2443e7556fc34e9296e1d13a0bb79c690e9b965211c90fecb62f544835a7` | `8c0c2443e7556fc34e9296e1d13a0bb79c690e9b965211c90fecb62f544835a7` | Exact |
| `metadata_sha256` | `c51a0638e7c042114b691452bed891bcd9adcad7c51822ece21cde58575e225d` | `c51a0638e7c042114b691452bed891bcd9adcad7c51822ece21cde58575e225d` | Exact |
| **`raw_float64_values_sha256`** | **`d40311619c162b2ee25987e002ec231720cba16d99ff55ec34782d70c0b7088e`** | **`d40311619c162b2ee25987e002ec231720cba16d99ff55ec34782d70c0b7088e`** | **Bit-exact `float64` recovery** |

*(Note: two earlier disposable drill DBs from an aborted pre-run, `vectorforge_restore_test_migdrill_20261219` and `vectorforge_restore_test_f64rec_20261219`, also remain preserved on `127.0.0.1:5437`.)*

---

## G. Data-Integrity Comparison for Both Integration Databases

Full row-by-row SHA-256 and catalog checks comparing migrated `vectorforge_restore_test_int_app` and `vectorforge_restore_test_int_bmk` (using `vectorforge_integration_app`, `7f3c2a9b41e0`) against read-only pre-migration originals (`04e499ce2ac0`):

| Check Dimension | `int_app` vs Original `vectorforge` (`5435`) | `int_bmk` vs Step 15.6.19 `5c778026` (`5437`) & Original `vectorforge_benchmark` (`5435`) |
|---|---|---|
| Alembic Revision | `04e499ce2ac0` → `7f3c2a9b41e0` | `04e499ce2ac0` → `7f3c2a9b41e0` |
| Tenant Count & `tenants_sha256` | `2` (`56b597b6...` — **match**) | `1` (`a288d946...` — **match**) |
| API-Key Count & `api_keys_sha256` | `6` (`5958db49...` — **match**) | `4` (`a856836b...` — **match**) |
| Collection Count, Dimensions, Tenant FKs (`collections_sha256`) | `3` (`8c0c2443...` — **match**) | `7` (`551327d2...` — **match**) |
| Vector Count | `5` (**match**, `0` dropped/dup) | `22,008` (**match**, `0` dropped/dup) |
| Vector IDs, Collection FKs, `created_at` (`vector_identity_timestamps_sha256`) | `412bdaa0...` — **match** | `8887acde...` — **match** |
| JSONB `metadata_sha256` | `c51a0638...` — **match** | `1db13988...` — **match** |
| Approved `float32_values_sha256` Baseline | `83c95f7c...` — **match** | `99c72d62...` — **match** |
| Schema Constraints & Indexes | `21` constraints (`+ck_collections_collections_dimension_max`), `11` btree indexes (`0` ANN), `vector_id` `COLLATE "C"` | `21` constraints (`+ck_collections_collections_dimension_max`), `11` btree indexes (`0` ANN), `vector_id` `COLLATE "C"` |

---

## H. API and Security Test Breakdown (`154 / 154 PASSED`)

All `154` API tests ran against live PostgreSQL (`127.0.0.1:5437/vectorforge_restore_test_int_pytest`) and isolated Redis (`127.0.0.1:6381/1`):

| Test Module | Passed / Total | Verified Security & Functional Coverage |
|---|---:|---|
| [test_app_lifecycle.py](../backend/tests/api/test_app_lifecycle.py) | `4 / 4` | Lifespan Redis isolation, engine disposal, monitor cancellation, sanitized shutdown logs |
| [test_auth_and_tenant_isolation.py](../backend/tests/api/test_auth_and_tenant_isolation.py) | `13 / 13` | Valid Bearer key, invalid/missing `401`, revoked/expired key `401`, disabled tenant `403`, key rotation, cross-tenant `404` boundary, spoofed body/header rejection, auth-before-search session separation & `REPEATABLE READ` |
| [test_collections.py](../backend/tests/api/test_collections.py) | `17 / 17` | Create/list/get/delete collections, `409` duplicates, `404` missing, `422` validation, cascade delete, rollback hygiene |
| [test_end_to_end_api.py](../backend/tests/api/test_end_to_end_api.py) | `4 / 4` | Full CRUD + search lifecycle across all 3 metrics, delete visibility, OpenAPI contract |
| [test_float32_contract_api.py](../backend/tests/api/test_float32_contract_api.py) | `1 / 1` | `dim=16001` `422`, `POST`/`GET` `float32` persistence round-trip, `1e-50`/`1e-200`/`1e39`/over-$M_D$/`< sqrt(FLT_MIN)` `422`, zero-vector insert `201` + L2/L1 `200` + cosine candidate `422` |
| [test_health.py](../backend/tests/api/test_health.py) | `11 / 11` | `/health` `200`, `/health/ready` `200`/`503` outage matrix without key writes or credential leaks |
| [test_http_hardening.py](../backend/tests/api/test_http_hardening.py) | `13 / 13` | TrustedHost, strict docs disabling, CORS allowlist |
| [test_metrics.py](../backend/tests/api/test_metrics.py) | `4 / 4` | Prometheus counters/histograms, cardinality & secret privacy |
| [test_postgres_connection_reliability.py](../backend/tests/api/test_postgres_connection_reliability.py) | `3 / 3` | Single-connection pool reuse, 6-concurrent searches, simulated DB error `500` + zero leaked pool connections |
| [test_pre_auth_rate_limiting.py](../backend/tests/api/test_pre_auth_rate_limiting.py) | `7 / 7` | Invalid key flood `429` before Postgres lookup, hashed IP keys, fail-closed `503` on Redis outage |
| [test_rate_limiting.py](../backend/tests/api/test_rate_limiting.py) | `5 / 5` | Multi-bucket `429` headers, search bucket separation, fail-closed `503` |
| [test_request_logging.py](../backend/tests/api/test_request_logging.py) | `3 / 3` | Request ID propagation and route-template JSON logs |
| [test_resource_metrics.py](../backend/tests/api/test_resource_metrics.py) | `3 / 3` | ResourceMonitor & `search_vectors_scanned_total` gauges/counters |
| [test_search.py](../backend/tests/api/test_search.py) | `34 / 34` | Cosine/Euclidean/Manhattan brute-force parity, empty collection `[]`, missing collection `404`, `k` variants & equal-distance tie-breaking, read-only DB session safety, dimension mismatch & cosine zero query `422`, `NaN`/`±Inf` `422`, invalid `k`/`metric`/`batch_size` `422`, `500` sanitization |
| [test_test_isolation_api.py](../backend/tests/api/test_test_isolation_api.py) | `2 / 2` | Runtime isolation guards against dev Redis DB 0 / default `vf` prefix |
| [test_vectors.py](../backend/tests/api/test_vectors.py) | `30 / 30` | Single & bulk atomic insert (`201`/`409`/`422`), `GET`/`DELETE` isolation, `NaN`/`±Inf`, metadata persistence |

**SQL Parameterization & Tenant/Collection Scoping Verified in Source:**
- [VectorRepository](../backend/app/storage/repository.py#L520-L645) binds `CollectionRecord.tenant_id == self._tenant_id` inside `_find_collection`, scopes all vector queries by `VectorRecord.collection_id == target_collection.id`, and passes query vectors exclusively via SQLAlchemy bound parameters (`%(values_1)s`, verified in captured SQL strings with zero string interpolation).
- **Pagination:** Keyset-paginated vector reads (`iter_vector_values` / `iter_vector_batches` ordered by `vector_id ASC LIMIT :batch_size` with `vector_id > :last_vector_id`) are verified in `test_repository_reads.py` and `test_repository_reads_postgres.py`; `POST /search` validates `batch_size` (`1..5000`) for API backward compatibility and enforces bounded Top-K via PostgreSQL `LIMIT :k` (`1..1000`).

---

## I. `Float32` Oracle Results (`22,008` Migrated Vectors)

Validated via `VectorSearchService.search` (`vectorforge_integration_app`, `REPEATABLE READ`) against an independent `float32`-quantized NumPy oracle (`FIXED_SEED = 20261215`) across all `7` collections in `vectorforge_restore_test_int_bmk`:

- **Total Query Coverage:** `5` deterministic queries × `24` `(scenario, metric, K)` cells = **`120` main queries** (`A1`/`B1`/`A2`/`B2` at `K=10`; `A3` & `B3` at `K=10` and `K=50`, all across `cosine`, `euclidean`, `manhattan`) + **`24` tie-fixture checks** (`bench_tie_fixture`, `k=8`, 3 metrics).
- **Exact Rank Agreement & Recall:** **`120 / 120` (`Recall = 1.0`, 0 rank inversions)** and **`8 / 8` exact `bench_tie_fixture` rank-order matches** across all 3 metrics.
- **Max Absolute Distance Error vs Independent `float32` Oracle:**
  - `cosine`: `<= 5.544e-08` (observed across `A1`–`B3`)
  - `euclidean`: `<= 3.516e-06` (`<= 8.245e-07` at `D=128`, `<= 1.534e-06` at `D=384`, `<= 3.516e-06` at `D=768`)
  - `manhattan`: `<= 1.337e-04` (`<= 1.339e-05` at `D=128`, `<= 4.997e-05` at `D=384`, `<= 1.337e-04` at `D=768`)

---

## J. Query Plans and Winner-Only Metadata Evidence

Verified via `EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)` on migrated `vectorforge_restore_test_int_bmk` (`vectorforge_integration_app`, `K=10`, `cosine`):

| Workload | Scan Plan | Sort / Limit Plan | Hydration Join | Execution Time | Buffers |
|---|---|---|---|---:|---|
| `bench_a3_10k_128` (`10,000 × 128`) | `Bitmap Index Scan (ix_vectors_collection_id)` → `Bitmap Heap Scan` (`10,000` rows evaluated) | `Sort (top-N heapsort, 27 kB Memory)` → `Limit (10 rows)` | `Nested Loop` → `Index Scan (pk_vectors, 10 loops)` | **`7.311 ms`** (`Planning: 1.048 ms`) | `984` shared hits, `0` reads, `0` temp |
| `bench_b3_2k_768` (`2,000 × 768`) | `Bitmap Index Scan (ix_vectors_collection_id)` → `Bitmap Heap Scan` (`2,000` rows evaluated) | `Sort (top-N heapsort, 27 kB Memory)` → `Limit (10 rows)` | `Nested Loop` → `Index Scan (pk_vectors, 10 loops)` | **`8.247 ms`** (`Planning: 0.197 ms`) | `6,479` shared hits, `0` reads, `0` temp |

- **Zero ANN Indexes:** `pg_index` confirms only `btree` indexes exist (`0` `hnsw`, `0` `ivfflat`).
- **No Full-Collection Vector Transfer & Winner-Only Metadata Hydration:** The CTE outer `SELECT` projects only `(topk.vector_id, topk.distance, vectors.metadata)` (`vectors.values` is never returned over TCP), and PostgreSQL joins `vectors` on `pk_vectors` (`Actual Loops = 10` for `K=10`) exclusively for winning rows.

---

## K. `p50` / `p95` / `p99` Benchmark Results (Scenario-Matched Fair Comparisons)

All Step 15.6.20.1 measurements ran on `vectorforge_restore_test_int_bmk` (`vectorforge_integration_app`) with `25` warm steady-state queries after `3` warmups (plus `1` explicitly isolated cold first query per scenario), `VECTORFORGE_PREAUTH_RATE_LIMIT_CAPACITY=10000`, `VECTORFORGE_RATE_LIMIT_*_CAPACITY=10000` on `127.0.0.1:8015` + isolated Redis `127.0.0.1:6381/2` (prefix `vfaudit_20261219`, cleaned via `SCAN` after run). Historical `p99` values below were computed by linear interpolation (`percentile_linear`) directly from the preserved `raw_latencies_ms` arrays in [vectorforge_baseline_2026-12-15.json](../benchmarks/results/vectorforge_baseline_2026-12-15.json) (`n=15` seq, `n=5` API) and [vectorforge_vectorized_baseline.json](../benchmarks/results/vectorized_exact_search_2026-12-17/vectorforge_vectorized_baseline.json) (`n=15` seq, `n=5` API).

> **Benchmark Scope Disclaimer:** These are local single-workstation loopback measurements on synthetic data under bounded Docker resource limits (`512 MiB` PG, `128 MiB` Redis), not production SLA guarantees.

### K.1 Scenario-Matched `VectorSearchService` Comparison (`cosine`, `K = 10`, `Concurrency = 1`)

| Scenario (`N × D`) | Step 15.6.13 Baseline `p50 / p95 / p99` (ms) | Step 15.6.15 Vectorized `p50 / p95 / p99` (ms) | Step 15.6.20.1 Cold 1st Query (Total / SQL ms) | Step 15.6.20.1 `SearchService` Warm `p50 / p95 / p99` (ms) | Step 15.6.20.1 DB SQL `p50 / p95 / p99` (ms) | QPS (20.1 vs 15 / 13) | Client Peak RSS (MB) / CPU (s) |
|---|---:|---:|---:|---:|---:|---|---|
| **A1** (`1,000 × 128`) | `408.042 / 636.479 / 766.557` | `187.558 / 310.763 / 318.332` | `69.054 / 16.247` | **`23.809 / 64.092 / 110.089`** | `12.400 / 46.503 / 75.345` | **`31.83`** vs `4.73` / `2.20` | `99.62` MB / `0.281` s |
| **B1** (`2,000 × 128`) | `834.987 / 910.181 / 953.165` | `335.662 / 387.245 / 392.095` | `54.207 / 40.510` | **`32.700 / 91.785 / 109.257`** | `17.229 / 59.123 / 64.456` | **`24.62`** vs `2.87` / `1.20` | `99.64` MB / `0.281` s |
| **A2** (`5,000 × 128`) | `2,018.093 / 2,167.426 / 2,169.596` | `844.097 / 943.645 / 944.774` | `33.265 / 21.303` | **`29.705 / 32.075 / 34.870`** | `19.081 / 20.432 / 20.510` | **`33.07`** vs `1.17` / `0.49` | `99.64` MB / `0.344` s |
| **A3** (`10,000 × 128`) | `4,053.754 / 4,258.392 / 4,275.467` | `1,646.356 / 1,757.710 / 1,786.430` | `37.664 / 27.520` | **`38.832 / 62.460 / 67.984`** | `27.482 / 43.418 / 52.428` | **`23.08`** vs `0.60` / `0.25` | `99.64` MB / `0.438` s |
| **B2** (`2,000 × 384`) | `3,930.693 / 5,429.581 / 5,547.501` | `1,164.881 / 1,317.205 / 1,361.367` | `29.209 / 15.684` | **`28.808 / 45.802 / 54.689`** | `16.362 / 26.450 / 30.867` | **`31.40`** vs `0.85` / `0.25` | `99.83` MB / `0.328` s |
| **B3** (`2,000 × 768`) | `4,717.033 / 4,917.822 / 4,969.693` | `1,956.717 / 2,167.726 / 2,250.450` | `50.895 / 34.445` | **`59.529 / 70.516 / 93.967`** | `41.088 / 51.437 / 64.447` | **`16.96`** vs `0.50` / `0.21` | `100.14` MB / `0.375` s |

### K.2 Full HTTP API (`127.0.0.1:8015`) Sequential Results (`n = 25` warm after `3` warmups)

| Scenario (`N × D`) | Metric | `K` | Cold 1st (ms) | Warm `p50 / p95 / p99` (ms) | QPS | Matched Baseline HTTP API `p50 / p95 / p99` (`n=5`) |
|---|---|---:|---:|---:|---:|---|
| **A1** (`1,000 × 128`) | `cosine` | `10` | `124.495` | **`45.880 / 54.557 / 61.865`** | `21.23` | 15.6.13: `459.950 / 465.566 / 465.920` · 15.6.15: `225.987 / 249.087 / 250.156` |
| **B1** (`2,000 × 128`) | `cosine` | `10` | `43.804` | **`46.959 / 72.933 / 93.402`** | `19.58` | *(no API row recorded in 15.6.13/15)* |
| **A2** (`5,000 × 128`) | `cosine` | `10` | `60.279` | **`56.609 / 84.590 / 95.090`** | `15.76` | *(no API row recorded in 15.6.13/15)* |
| **A3** (`10,000 × 128`) | `cosine` | `10` | `63.223` | **`61.122 / 72.976 / 80.411`** | `16.01` | 15.6.13: `3,999.311 / 4,025.333 / 4,029.431` · 15.6.15: `1,734.162 / 1,827.617 / 1,829.005` |
| **B2** (`2,000 × 384`) | `cosine` | `10` | `51.114` | **`53.770 / 64.818 / 78.072`** | `17.99` | *(no API row recorded in 15.6.13/15)* |
| **B3** (`2,000 × 768`) | `cosine` | `10` | `69.886` | **`73.951 / 100.877 / 114.253`** | `12.30` | *(no API row recorded in 15.6.13/15)* |
| **A3** (`10,000 × 128`) | `cosine` | `50` | — | **`69.188 / 117.313 / 123.166`** | `13.47` | *(API `K=50` not recorded in 15.6.13/15)* |
| **A3** (`10,000 × 128`) | `euclidean` | `10` | — | **`50.432 / 65.114 / 103.943`** | `18.52` | — |
| **A3** (`10,000 × 128`) | `manhattan` | `10` | — | **`56.562 / 79.898 / 88.426`** | `16.00` | — |
| **B3** (`2,000 × 768`) | `cosine` | `50` | — | **`75.766 / 87.940 / 95.313`** | `13.05` | — |
| **B3** (`2,000 × 768`) | `euclidean` | `10` | — | **`59.302 / 82.549 / 84.700`** | `16.10` | — |
| **B3** (`2,000 × 768`) | `manhattan` | `10` | — | **`58.095 / 85.355 / 87.741`** | `15.57` | — |

### K.3 HTTP API Concurrency (`cosine`, `K = 10`, `n = 24`) & Container Resource Snapshot

| Scenario (`N × D`) | Concurrency | `p50 / p95 / p99` (ms) | Mean (ms) | QPS | Matched Service Concurrency Baselines (`C=2`) |
|---|---:|---:|---:|---:|---|
| **A2** (`5,000 × 128`) | `2` | `70.605 / 106.186 / 136.127` | `76.500` | `18.92` | 15.6.13 `SearchService`: `3,739.828` ms (`0.533` QPS) · 15.6.15: `1,521.700` ms (`1.303` QPS) |
| **A2** (`5,000 × 128`) | `4` | `126.353 / 174.569 / 189.312` | `128.228` | `23.24` | *(C=4 not run in 15.6.13/15)* |
| **A3** (`10,000 × 128`) | `2` | `80.309 / 97.937 / 130.140` | `82.126` | `17.79` | — |
| **A3** (`10,000 × 128`) | `4` | `158.118 / 247.137 / 258.138` | `165.051` | `19.09` | — |
| **B3** (`2,000 × 768`) | `2` | `97.634 / 143.522 / 152.401` | `103.548` | `15.40` | 15.6.13 `SearchService`: `8,887.548` ms (`0.221` QPS) · 15.6.15: `3,451.682` ms (`0.570` QPS) |
| **B3** (`2,000 × 768`) | `4` | `166.578 / 191.884 / 227.653` | `165.503` | `18.78` | — |

- **`docker stats --no-stream` post-benchmark:**
  - `vectorforge-pgvector-dr-rehearsal`: **`222.3 MiB / 512 MiB` (`43.43%`), `0.89%` CPU**
  - `vectorforge-redis-integration`: **`4.152 MiB / 128 MiB` (`3.24%`), `0.80%` CPU**
- **Matched HTTP API Speedup:** `A1` (`1,000 × 128`): **`10.0×` vs Step 15.6.13 / `4.9×` vs Step 15.6.15** (`p50`); `A3` (`10,000 × 128`): **`65.4×` vs Step 15.6.13 / `28.4×` vs Step 15.6.15** (`p50`). *(Note: `api_server_process` RSS sampling via `psutil.Process(api_proc.pid)` in the audit script recorded an anomalous `3.3 MiB` / `0.0` CPU figure because the Windows child handle returned launcher memory rather than the uvicorn worker tree; client-side RSS `99.62–100.14 MiB` and container `docker stats` are reported accurately above.)*

---

## L. Infrastructure Preservation Evidence

Read-only inspection confirmed zero unintended mutations across all original and historical environments:

| Service / Resource | Identifier | Observed State & Verification |
|---|---|---|
| Original PostgreSQL | `vectorforge-postgres` (`fb9485aad1bc`, `127.0.0.1:5435`) | `Up (healthy)`, `92.79 MiB / 3.782 GiB` (`2.40%`). Read-only checks: `vectorforge` (`04e499ce2ac0`, `2/6/3/5`, `pgvector=0`), `vectorforge_test` (`04e499ce2ac0`, `0/0/0/0`, `pgvector=0`), `vectorforge_staging` (`04e499ce2ac0`, `2/3/0/0`, `pgvector=0`), `vectorforge_restore_test_0898722c` (`04e499ce2ac0`, `2/3/0/0`, `pgvector=0`), `vectorforge_benchmark` (`04e499ce2ac0`, `1/4/7/22008`, `pgvector=0`). |
| Original Redis | `vectorforge-redis` (`63c1c405c2f2`, `127.0.0.1:6380`) | `Up (healthy)`, `5.289 MiB / 256 MiB` (`2.07%`). Read-only `INFO keyspace`: `db0: 911 keys`, `db2: 5 keys`. |
| Original Staging API | `vectorforge-api-local-staging` (`e1925cf8b3d2`, `127.0.0.1:8011`) | `Exited (255) 30 hours ago` — untouched and never restarted. |
| Integration Redis (Separate) | `vectorforge-redis-integration` (`211c2f53e6ca`, `127.0.0.1:6381`) | `Up`, `4.152 MiB / 128 MiB`, dedicated isolated container (`test_redis` on `/1`, benchmark on `/2` with prefix `vfaudit_20261219` cleaned via `SCAN`). |
| DR PostgreSQL Cluster | `vectorforge-pgvector-dr-rehearsal` (`7263140c95e3`, `127.0.0.1:5437`) | `Up (healthy)`, volume `vectorforge-pgvector-dr-data`, network `vectorforge-pgvector-dr-net`. Step 15.6.19 DBs (`_d5266329`, `_e1cd5edd`, `_5c778026`, `_09f516d6`) untouched. |
| Preserved Backups | `<external-backup-root>\pgvector-dr-rehearsal-20261218` & `pgvector-integration-20261218` | All Step 15.6.19 `.dump`/`.manifest.json` files and Step 15.6.20 pre- (`25f7bb6a`, `b58d8d70`) & post-migration (`1826abcb`) `.dump`/`.manifest.json` files present and intact. |

---

## M. Git Status and Changed-File Summary

- `git status --short`: repository has no initial commit (`A .gitmodules`, `A legacy/Your-OWN-AI`, untracked workspace directories `.gitignore`, `backend/`, `benchmarks/`, `docs/`, `scripts/`, `tests/`, `.env.*.example`, `docker-compose*.yml`, `docker/`, `requirements.txt`).
- `git diff --stat`: empty (no tracked diffs).
- `git diff --check`: exit code `0` (clean whitespace check).
- `git ls-files --others --exclude-standard | Select-String "\.env|\.dump|secret|password"`: matched **only** `.env.example`, `.env.local-staging.example`, and `.env.production.example` (no `.env` secret files, backup dumps, or password files exposed).

---

## N. Outstanding Limitations and Risks

1. **Primary Cluster Untouched:** `vectorforge-postgres` (`postgres:17-alpine`) and `vectorforge-api-local-staging` do **not** have `pgvector` installed; Step 15.6.20 changes are proven on the isolated Debian `pgvector` DR cluster only and await an explicit cutover milestone.
2. **Extension Superuser Requirement:** On PostgreSQL 17 with `pgvector 1.0.0`, `CREATE EXTENSION IF NOT EXISTS vector` is marked non-trusted (`superuser = True`), requiring administrative privileges when running the initial `7f3c2a9b41e0` migration on a fresh database (once installed, non-superuser `IF NOT EXISTS` passes and least-privilege `vectorforge_integration_app` executes all runtime DML/search queries).
3. **One-Way Float32 Quantization on Downgrade:** As demonstrated in Sections E and F, `alembic downgrade 04e499ce2ac0` restores `double precision[]` schema cleanly without recovering discarded `float64` mantissas; bit-exact rollback relies on preserved custom `pg_dump` archives.
4. **Loopback Pre-Auth Rate Limit in High-Burst Local Tests:** Under `C=4` local concurrency (`>300` rapid requests from `127.0.0.1`), `PreAuthRateLimitMiddleware`'s default `300`-token per-IP bucket triggers HTTP `429` unless configured appropriately for high-volume loopback load benchmarks.
5. **No Static Type Checker / Live Docker Image Rebuild:** Neither `mypy` nor `pyright` is configured in the repository, and `backend/Dockerfile` build execution was deferred under workstation RAM constraints.

---

## O. Final Step 15.6.20 Acceptance Decision

**ACCEPTED (`PASS`)** — Step 15.6.20 meets all acceptance gates on isolated DR/integration infrastructure. Ready for subsequent cutover/readiness planning in Step 15.6.21 when explicitly authorized. *(Step 15.6.21 has not been started.)*
