# VectorForge Step 15.6.13 — Exact Vector Search Performance & Scalability Baseline Report

**Run ID:** `vfbench_20261217T142334Z_d2de83`  
**Executed At (UTC):** `2026-12-17T14:23:35Z` (report series `2026-12-15`)  
**Verdict:** **PASS WITH GAPS** (All planned direct, Top-K, bounded concurrency, correctness, and API overhead benchmarks completed; see Section N for preflight staging container status and API worker RSS measurement gap.)

---

## 1. Environment & Configuration

| Component | Observed Value |
|---|---|
| **OS** | Microsoft Windows 10 Home Single Language (`10.0.19045-SP0`) |
| **CPU** | `Intel(R) Core(TM) i3-8130U CPU @ 2.20GHz` (2 physical cores, 4 logical processors) |
| **RAM** | 8,103.1 MiB installed; 1,032.2 MiB free at preflight / 1,320.9 MiB free at benchmark start |
| **Disk (C:)** | 27.68 GiB free at start (27.51 GiB free at completion) |
| **Python / NumPy** | Python `3.13.9` (`.venv`), NumPy `2.5.5`, SQLAlchemy `2.1.10`, psycopg `3.3.10`, redis `8.2.0` |
| **Docker** | Docker `29.7.2` |
| **PostgreSQL** | `PostgreSQL 17.12` (`postgres:17-alpine` in `vectorforge-postgres`, `127.0.0.1:5435`) |
| **Redis** | `Redis 7.4.12` (`redis:7-alpine` in `vectorforge-redis`, `127.0.0.1:6380`, `databases=16`, `appendonly=yes`, `maxmemory=128mb`, `noeviction`) |
| **Git Status** | No commits yet on `master` (uncommitted working tree) |
| **Alembic Revision** | `04e499ce2ac0` (`enforce_mandatory_collection_tenant_ownership`, head) |
| **Search Implementation** | [search_service.py](../../backend/app/services/search_service.py) (`VectorSearchService.search`), `REPEATABLE READ`, keyset pagination `batch_size=1000`, `cosine_distance` ([distance.py](../../backend/app/core/distance.py)), bounded max-heap Top-K |
| **Storage Format** | `vectors.values` as PostgreSQL `ARRAY(DOUBLE_PRECISION)`, `vectors.metadata` as `JSONB`; B-tree indexes `pk_vectors`, `ix_vectors_collection_id`, `uq_vectors_collection_id_vector_id` |
| **Pool Config** | `pool_size=3`, `max_overflow=2`, `pool_timeout=5.0s`, `statement_timeout_ms=30000`, `idle_in_transaction_timeout_ms=60000` |
| **Benchmark Isolation** | DB `vectorforge_benchmark`, role `vectorforge_benchmark_app` (`SELECT`-only, `NOSUPERUSER`, `NOCREATEDB`, `NOCREATEROLE`, `NOINHERIT`, `NOBYPASSRLS`, `CONNECTION LIMIT 10`), Redis DB `3`, prefix `vfbench_20261217_9f4a` |

> [!NOTE]
> Using Redis logical DB `3` and prefix `vfbench_20261217_9f4a` provides organizational isolation only, not Redis ACL security.

---

## 2. Dataset Setup (Seed `20261215`)

All datasets were seeded deterministically through `VectorRepository.create_collection` and `VectorRepository.add_vectors` (batch size 500) under benchmark tenant `vfbench_tenant_20261215` (`8d5a4971-139b-4b4c-a5d4-f3645f0c6c5e`) with metadata marker `benchmark_run_id`.

| Scenario | Collection | Vectors | Dimension | Raw Float64 Payload | Notes |
|---|---|---:|---:|---:|---|
| Tie Fixture | `bench_tie_fixture` | 8 | 16 | 1.0 KiB | Intentional collinear/orthogonal cosine ties |
| A1 | `bench_a1_1k_128` | 1,000 | 128 | 0.98 MiB | Vector count scaling baseline |
| A2 | `bench_a2_5k_128` | 5,000 | 128 | 4.88 MiB | Vector count scaling (5x) |
| A3 | `bench_a3_10k_128` | 10,000 | 128 | 9.77 MiB | Vector count scaling (10x) |
| B1 | `bench_b1_2k_128` | 2,000 | 128 | 1.95 MiB | Dimension scaling baseline |
| B2 | `bench_b2_2k_384` | 2,000 | 384 | 5.86 MiB | Dimension scaling (3x) |
| B3 | `bench_b3_2k_768` | 2,000 | 768 | 11.72 MiB | Dimension scaling (6x) |

- **Total stored in `vectorforge_benchmark`:** 1 tenant, 2 API keys (1 active, 1 revoked), 7 collections, 22,008 vectors.
- **Database size:** `7,926 KiB` (`8,115,891` bytes) before seeding → `57.599 MiB` (`60,397,235` bytes; `vectors` total relation size `50 MB`) after seeding.

---

## 3. Exact-Search Correctness (NumPy `float64` Oracle)

Independent cosine distance reference computed in NumPy `float64` with strict `(distance, vector_id)` ascending sort.

| Scenario | Queries | K | Min Recall@K | Exact Order Match | Duplicate IDs | Max Distance Diff | Status |
|---|---:|---:|---:|---:|---:|---:|---|
| Tie Fixture | 1 | 6 | 1.0 | 1 / 1 | 0 | `0.0` | PASS |
| A1 (`1k × 128`) | 10 | 10 | 1.0 | 10 / 10 | 0 | `2.22e-16` | PASS |
| A2 (`5k × 128`) | 10 | 10 | 1.0 | 10 / 10 | 0 | `2.22e-16` | PASS |
| A3 (`10k × 128`) | 10 | 10 | 1.0 | 10 / 10 | 0 | `2.22e-16` | PASS |
| A3 (`10k × 128`) | 10 | 50 | 1.0 | 10 / 10 | 0 | `2.22e-16` | PASS |
| B1 (`2k × 128`) | 10 | 10 | 1.0 | 10 / 10 | 0 | `1.11e-16` | PASS |
| B2 (`2k × 384`) | 10 | 10 | 1.0 | 10 / 10 | 0 | `1.11e-16` | PASS |
| B3 (`2k × 768`) | 10 | 10 | 1.0 | 10 / 10 | 0 | `1.11e-16` | PASS |
| B3 (`2k × 768`) | 10 | 50 | 1.0 | 10 / 10 | 0 | `1.11e-16` | PASS |

All returned IDs, tie-break ordering, and float64 cosine distances matched the independent reference within `<= 2.22e-16` (1 IEEE-754 float64 ULP).

---

## 4. Sequential Performance Results (`K=10`, 3 Warmups + 15 Measured Queries)

### A. Vector Count Scaling (`D = 128`)

| Scenario | Vectors | Dim | p50 (ms) | p95 (ms) | Max (ms) | Mean (ms) | Stdev (ms) | QPS | Mean SQL (ms) | SQL Share |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| A1 | 1,000 | 128 | 408.042 | 636.479 | 799.076 | 455.683 | 117.533 | 2.195 | 93.852 | 20.60% |
| B1 *(ref)* | 2,000 | 128 | 834.987 | 910.181 | 963.911 | 832.067 | 56.416 | 1.202 | 167.359 | 20.11% |
| A2 | 5,000 | 128 | 2,018.093 | 2,167.426 | 2,170.139 | 2,026.351 | 85.430 | 0.493 | 399.410 | 19.71% |
| A3 | 10,000 | 128 | 4,053.754 | 4,258.392 | 4,279.736 | 4,056.798 | 128.379 | 0.246 | 802.324 | 19.78% |

### B. Embedding Dimension Scaling (`N = 2,000`)

| Scenario | Vectors | Dim | p50 (ms) | p95 (ms) | Max (ms) | Mean (ms) | Stdev (ms) | QPS | Mean SQL (ms) | SQL Share |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| B1 | 2,000 | 128 | 834.987 | 910.181 | 963.911 | 832.067 | 56.416 | 1.202 | 167.359 | 20.11% |
| B2 | 2,000 | 384 | 3,930.693 | 5,429.581 | 5,576.981 | 3,999.870 | 825.510 | 0.250 | 988.284 | 24.71% |
| B3 | 2,000 | 768 | 4,717.033 | 4,917.822 | 4,982.661 | 4,740.058 | 98.402 | 0.211 | 983.465 | 20.75% |

*(Note: B2 exhibited elevated variance `stdev=825.5 ms` during the 15-query run; in the subsequent 5-query diagnostic pass on B2, mean latency was `2,535.131 ms` vs `4,780.846 ms` for B3 and `797.977 ms` for B1, which aligns closely with 3x vs 6x dimension scaling.)*

### C. Top-K Selection Scaling (`A3: 10,000 × 128`, 2 Warmups + 8 Measured Queries)

| Top-K | Queries | p50 (ms) | p95 (ms) | Max (ms) | Mean (ms) | Stdev (ms) | QPS |
|---:|---:|---:|---:|---:|---:|---:|---:|
| 10 | 8 | 4,144.225 | 4,437.693 | 4,527.679 | 4,140.236 | 224.956 | 0.242 |
| 50 | 8 | 4,038.773 | 4,317.374 | 4,381.760 | 4,100.062 | 142.837 | 0.244 |
| 100 | 8 | 4,071.211 | 4,263.030 | 4,338.573 | 4,070.959 | 129.162 | 0.246 |

---

## 5. Bounded Concurrency (`C=1` vs `C=2`, 16 Queries Each, `K=10`)

| Scenario | Concurrency | p50 (ms) | p95 (ms) | Max (ms) | Mean (ms) | Wall (s) | QPS | CPU Time (s) | Peak RSS (MiB) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| A2 (`5k × 128`) | 1 | 2,061.139 | 2,283.985 | 2,362.452 | 2,089.410 | 33.4306 | 0.479 | 24.2188 | 147.90 |
| A2 (`5k × 128`) | 2 | 3,739.828 | 3,932.910 | 3,948.075 | 3,746.005 | 30.0235 | 0.533 | 26.0938 | 148.52 |
| B3 (`2k × 768`) | 1 | 4,723.950 | 5,778.619 | 6,561.269 | 4,892.022 | 78.2724 | 0.204 | 54.4844 | 184.35 |
| B3 (`2k × 768`) | 2 | 8,887.548 | 11,335.713 | 11,657.067 | 8,940.210 | 72.4234 | 0.221 | 61.0000 | 217.38 |

Moving from concurrency 1 to 2 increased aggregate throughput by only **+11.3%** on A2 (`0.479 → 0.533 QPS`) and **+8.3%** on B3 (`0.204 → 0.221 QPS`), while p50 latency increased by **+81.4%** on A2 and **+88.1%** on B3 due to Python GIL contention during per-vector scoring/decoding and shared 2-core host CPU saturation.

---

## 6. API Overhead Benchmark (`127.0.0.1:8015`, `--workers 1`)

| Endpoint / Test | Count | Status | p50 (ms) | Mean (ms) | Max (ms) | Direct p50 (ms) | Notes |
|---|---:|---:|---:|---:|---:|---:|---|
| `GET /health` | 1 | 200 | 2.914 | 2.914 | 2.914 | — | `{"status":"ok","service":"vectorforge"}` |
| `GET /health/ready` | 1 | 200 | 277.619 | 277.619 | 277.619 | — | `postgres: ok`, `redis: ok` |
| `GET /collections` | 1 | 200 | 55.351 | 55.351 | 55.351 | — | 7 collections; `X-RateLimit-Remaining: 119/120` |
| Invalid API key (`GET /collections`) | 1 | 401 | 12.038 | 12.038 | 12.038 | — | Properly rejected |
| Revoked API key (`GET /collections`) | 1 | 401 | 12.434 | 12.434 | 12.434 | — | Properly rejected |
| `POST .../bench_a1_1k_128/search` | 5 | 200 | 459.950 | 450.950 | 466.008 | 408.042 | 5/5 exact oracle match; `Remaining: 25/30` |
| `POST .../bench_a3_10k_128/search` | 5 | 200 | 3,999.311 | 3,982.697 | 4,030.456 | 4,053.754 | 5/5 exact oracle match; `Remaining: 29/30` |

At 1,000 × 128 (`A1`), median HTTP API latency was **51.9 ms** above direct service p50 (consistent with the `55.351 ms` `GET /collections` baseline for FastAPI routing, Bearer SHA-256 DB authentication, Redis pre-auth + tenant/key token-bucket Lua checks, and Pydantic serialization). At 10,000 × 128 (`A3`), ~50 ms of API overhead is ~1.3% of the ~4,000 ms search time and falls within normal query variance (`stdev 128.4 ms`).

---

## 7. Memory & Resource Behavior

- **Benchmark Python Process RSS** (sampled at 50 ms intervals): `93.75 MiB` start → `97.98 MiB` peak (A1) → `115.95 MiB` peak (A3) → `190.39 MiB` peak (B3 sequential) → `217.38 MiB` peak (B3 concurrency=2). Memory returned toward baseline (`147–160 MiB`) between scenarios; no unbounded growth observed.
- **PostgreSQL Container (`vectorforge-postgres`)**: `119.6 MiB` before → `123.9 MiB` after (`3.20%` of `3.782 GiB` Docker limit).
- **Redis Container (`vectorforge-redis`)**: `4.68 MiB` (`1.66 MiB` `used_memory`) before → `4.93 MiB` (`1.66 MiB` `used_memory`) after; 7 benchmark keys created under `vfbench_20261217_9f4a:*` and cleanly removed (`0` remaining).

---

## 8. Diagnostic Search Internals Breakdown (5-Query Separate Diagnostic Pass)

| Scenario | Lookup (ms) | DB Fetch + Tuple Decode (ms) | Python Scoring + Heap (ms) | Hydration (ms) | Total (ms) | DB Fetch % | Scoring + Heap % |
|---|---:|---:|---:|---:|---:|---:|---:|
| A1 (`1k × 128`) | 3.408 | 172.194 | 225.525 | 6.723 | 413.496 | 41.64% | 54.54% |
| A2 (`5k × 128`) | 3.319 | 885.723 | 1,111.316 | 6.810 | 2,014.421 | 43.97% | 55.17% |
| A3 (`10k × 128`) | 2.747 | 1,756.721 | 2,354.826 | 6.517 | 4,129.701 | 42.54% | 57.02% |
| B1 (`2k × 128`) | 3.228 | 347.695 | 433.988 | 6.756 | 797.977 | 43.57% | 54.39% |
| B2 (`2k × 384`) | 3.204 | 1,235.114 | 1,278.380 | 12.284 | 2,535.131 | 48.72% | 50.43% |
| B3 (`2k × 768`) | 3.051 | 2,035.447 | 2,717.808 | 18.293 | 4,780.846 | 42.58% | 56.85% |

*Note: Production SQLAlchemy cursor instrumentation (`SqlObserver`) showed raw SQL execution took `19.71%–24.71%` of total wall time (`~802 ms` for A3, `~983 ms` for B3). The remaining ~22%–24% inside `DB Fetch + Tuple Decode` is Psycopg/SQLAlchemy row materialization and `tuple(float(v) for v in raw_values)` conversion in `VectorRepository.iter_vector_values`.*

---

## 9. Performance Interpretation

1. **Does latency grow approximately linearly with vector count?** Yes. At `D=128`, median latency scaled almost strictly linearly: `408.0 ms` (1k) → `835.0 ms` (2k, `2.05x`) → `2,018.1 ms` (5k, `4.95x`) → `4,053.8 ms` (10k, `9.93x`), or `~0.405 ms` per vector.
2. **How strongly does embedding dimension affect latency?** Strongly and super-linearly/linearly with `D` due to per-element Python loops (`_validate_pair`, scaling, dot product, norm) and `ARRAY(DOUBLE_PRECISION)` decoding: at `N=2,000`, `D=128 → 768` (`6x`) increased p50 latency `5.65x` (`835.0 ms → 4,717.0 ms`).
3. **Does Top-K materially change search time?** No (for `K=10, 50, 100` at `10,000 × 128`, p50 stayed between `4,038.8 ms` and `4,144.2 ms`), because full-collection streaming and scoring dominate while the bounded heap and final hydration of 10–100 rows take `< 20 ms`.
4. **Does concurrency 2 improve throughput?** Marginally (`+11.3%` on A2, `+8.3%` on B3) at the cost of nearly doubling p50 latency (`+81.4%` to `+88.1%`), because Python's GIL serializes CPU-bound pure-Python distance loops within a single process.
5. **Is PostgreSQL retrieval or Python scoring the dominant observed bottleneck?** **Python-side per-vector execution is the dominant bottleneck (~75–80% of wall time)**: ~50–57% in pure-Python `cosine_distance` + heap loop and ~20–24% in SQLAlchemy/Python `tuple(float(...))` decoding, whereas PostgreSQL SQL execution accounts for ~20–25%.
6. **Does memory remain bounded under the tested workload?** Yes. Keyset pagination (`batch_size=1000`) kept Python RSS bounded at `<= 190.4 MiB` (sequential) and `<= 217.4 MiB` (concurrency=2), and PostgreSQL at `123.9 MiB`.
7. **Is current brute-force search acceptable for the demonstrated dataset sizes?** Only for low-concurrency workloads under ~1,000–2,000 low-dimensional vectors (`~408–835 ms` at `128d`). At `10,000 × 128` (`4.05 s`) or `2,000 × 768` (`4.72 s`), single-query latency exceeds typical interactive API budgets and drops throughput below `0.25 QPS`.
8. **At what measured workload should ANN benchmarking become the next experiment?** Based on these measurements, exact search first needs **vectorized brute-force batch scoring (NumPy)** + reduced per-element Python validation/decoding overhead before or alongside evaluating ANN (pgvector/HNSW) for workloads above **~5,000–10,000 vectors** or **`>= 384` dimensions** where sub-second p95 latency or multi-user concurrency is required.

---

## 10. Limitations & Infrastructure Integrity

- **Sample sizes**: Sequential scenarios used `15` measured queries (`8` for Top-K, `16` for concurrency, `5` for API search); `p95` reflects empirical sample percentiles and `p99` is intentionally omitted.
- **API worker RSS**: The spawned `uvicorn` process PID tracked the `.venv` Windows launcher stub (`3.34 MiB`) rather than the child Python worker process RSS.
- **Original staging API (`vectorforge-api-local-staging`)**: Was already in `Exited (255)` state from `2026-12-15` at preflight (`127.0.0.1:8011` closed) and was not restarted per safety rules.
- **Original databases & Redis**: Verified untouched post-benchmark (`vectorforge`: 2 tenants, 6 keys, 3 collections, 5 vectors; `vectorforge_test`: 0/0/0/0; `vectorforge_staging`: 2/3/0/0; `vectorforge_restore_test_0898722c`: 2/3/0/0; Redis DB 0: 911 keys, DB 2: 5 keys, DB 3: 0 keys).

---

## 11. Recommendation

**Next targeted experiment: Vectorized Brute-Force + Batch Decoding (before ANN indexing).**  
Measured evidence shows PostgreSQL SQL execution is only ~20% of latency (`~800 ms` for 10,000×128), while pure-Python per-vector validation/scoring and `tuple(float(...))` unpacking consume ~75–80% (`~3,250 ms`) and cause GIL serialization under concurrency. Switching batch scoring to vectorized NumPy (which releases the GIL during C-level BLAS/array operations) and optimizing batch array unpacking should yield an immediate multi-fold speedup with 100% exact Recall@K before introducing pgvector/HNSW complexity.
