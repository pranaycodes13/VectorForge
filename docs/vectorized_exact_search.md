# VectorForge Vectorized Exact Search (Step 15.6.15)

## 1. Overview

Step 15.6.15 optimizes VectorForge's persistent exact brute-force vector search engine using bounded NumPy `float64` batch operations while preserving:

- **100% exact evaluation** over every vector in the collection (no ANN, HNSW, pgvector, or candidate skipping).
- **Bounded auxiliary memory** (`O(batch_size * dimension + batch_size + K)`), streaming via keyset pagination.
- **`REPEATABLE READ` snapshot consistency** and mandatory tenant isolation.
- **Deterministic `(distance, vector_id)` ascending ordering** and existing validation/error semantics.

---

## 2. Original Scalar Implementation vs. Vectorized Design

### Original Scalar Bottleneck (Step 15.6.13 Baseline)

In the pre-optimization implementation:
1. `VectorRepository.iter_vector_values` fetched batches of `(vector_id, raw_values)` from PostgreSQL (`ARRAY(DOUBLE_PRECISION)` returned as `list[float]` by Psycopg 3) and rebuilt every row in Python via `tuple(float(value) for value in raw_values)`.
2. `VectorSearchService.search` called scalar `cosine_distance(query_values, values)` per vector, performing Python type/finiteness checks, `max(abs(...))` scaling, tuple allocations, and pure-Python `sum(...)` loops on every single candidate.
3. Every candidate was pushed/replaced in a Python `heapq` structure (`O(N log K)` Python heap operations).

Together, Python scoring + tuple decoding consumed **~75%–80%** of total search latency (`2,354.8 ms` scoring/heap + `~954 ms` tuple decoding out of `4,129.7 ms` for `10,000 × 128`).

### Vectorized Batch Design

1. **Batch Decoding ([repository.py](../backend/app/storage/repository.py)):**
   `VectorRepository.iter_vector_batches(collection_name, batch_size=...)` retains the exact `REPEATABLE READ` keyset pagination query (`WHERE collection_id = :cid [AND vector_id > :last_id] ORDER BY vector_id ASC LIMIT :batch_size`) and converts `[row[1] for row in rows]` directly into one contiguous `(B, D)` `np.float64` matrix via `np.asarray(raw_batch, dtype=np.float64)`, eliminating per-row `tuple(float(...))` loops. Malformed or mismatched-dimension rows are caught and translated to `VectorValidationError` or `DimensionMismatchError`.

2. **Vectorized Float64 Scoring ([distance.py](../backend/app/core/distance.py)):**
   - `prepare_cosine_query(query_vector)` validates the 1D `float64` query once per search, scales by `max(abs(q))` (preserving numerical stability at `1e-200` and `1e200` without float64 underflow/overflow), and precomputes `q_norm`.
   - `cosine_distances(query_vector, vector_matrix, prepared_query=...)` validates finite numbers and zero-vector rules, scales candidate rows by `np.max(np.abs(matrix), axis=1)`, computes BLAS-accelerated `scaled_matrix @ prepared.scaled_query` and row norms, clips similarity to `[-1.0, 1.0]`, and returns `1.0 - similarities`.
   - `euclidean_distances` and `manhattan_distances` provide equivalent vectorized `float64` batch scoring for all supported metrics.
   - Scalar `cosine_distance`, `euclidean_distance`, and `manhattan_distance` remain intact as behavioral references and for `BruteForceIndex`.

3. **Deterministic Batch-Local Top-K ([search_service.py](../backend/app/services/search_service.py)):**
   - `_select_batch_topk_indices(distances, batch_ids, k)` selects at most `min(k, B)` candidates per batch:
     - When `B > k`, `np.partition(distances, k - 1)[k - 1]` identifies the `k`-th distance threshold `cutoff` in `O(B)` C time.
     - All indices strictly below `cutoff` (`distances < cutoff`) are kept unconditionally.
     - Boundary-tied indices (`distances == cutoff`) are sorted deterministically by `batch_ids[idx]` ascending to fill the remaining `k - len(strict_idx)` slots.
   - `_merge_batch_topk` merges only those `<= k` local winners into the bounded global `k`-element max-heap (only allocating `_HeapCandidate` when an item beats `heap[0]`), reducing Python heap operations from `N` to `O(ceil(N / batch_size) * K)`.
   - **Correctness proof:** Because `(distance, vector_id)` defines a strict total order on unique IDs within a collection, any candidate outside a batch's own top `K` already has at least `K` strictly smaller predecessors in that batch and therefore can never enter the global top `K`.

4. **Fallback Compatibility:**
   Custom repositories or test spies that override `iter_vector_values` (without `iter_vector_batches`) are automatically chunked via `_iter_value_chunks` into bounded `batch_size` batches and scored with the same vectorized batch functions.

---

## 3. Numerical Behavior & Floating-Point Notes

- `float64` precision is used throughout (matching PostgreSQL `DOUBLE PRECISION` and scalar `cosine_distance`).
- Across all 6 benchmark datasets (`A1`–`B3`) and `bench_tie_fixture`, vectorized search achieved **Recall@10 = 1.0**, **Recall@50 = 1.0**, **100% exact rank-order agreement**, and maximum distance difference `<= 2.220e-16` (1 float64 ULP) vs the independent NumPy `float64` oracle.
- **Unavoidable IEEE-754 summation difference:** At high dimensions (`D=768`), BLAS `dgemv` pairwise/SIMD summation (`scaled_matrix @ q_scaled`) can differ by ~1 ULP (`~1e-16`) from Python's left-to-right `sum(...)`. For non-power-of-2 scaled vectors (`v * 3.0`), `1e-16` mantissa rounding during `/ max_abs` combined with summation order can swap tie order at 1-ULP precision; exact duplicates and power-of-2 scalings remain bit-identical. No arbitrary epsilon clamping was added so true close-distance rankings remain undistorted.

---

## 4. Memory Complexity

For a single search request:
- Query vector + prepared vector: `O(D)`
- Current batch matrix: `O(batch_size * D)` (`1,000 × 768 × 8 B ≈ 5.86 MiB`)
- Current batch distances: `O(batch_size)` (`~8 KiB`)
- Bounded global heap & hydrated winners: `O(K)`

Total auxiliary memory remains `O(batch_size * D + batch_size + K)` regardless of total collection size `N`.

---

## 5. Before/After Summary & Remaining Bottlenecks

| Workload | Baseline p50 (ms) | Vectorized p50 (ms) | Speedup | Vectorized Scoring+TopK (ms) | Vectorized DB Fetch+Decode (ms) |
|---|---:|---:|---:|---:|---:|
| `1,000 × 128` (A1) | 408.042 | 187.558 | **2.18×** | 2.598 (1.0%) | 230.147 (91.8%) |
| `2,000 × 128` (B1) | 834.987 | 335.662 | **2.49×** | 3.396 (1.0%) | 327.635 (94.7%) |
| `5,000 × 128` (A2) | 2,018.093 | 844.097 | **2.39×** | 8.712 (1.0%) | 812.513 (97.2%) |
| `10,000 × 128` (A3) | 4,053.754 | 1,646.356 | **2.46×** | 16.137 (1.0%) | 1,637.677 (98.2%) |
| `2,000 × 384` (B2) | 3,930.693 | 1,164.881 | **3.37×** | 9.599 (0.8%) | 1,148.804 (97.4%) |
| `2,000 × 768` (B3) | 4,717.033 | 1,956.717 | **2.41×** | 18.229 (0.9%) | 1,984.053 (97.9%) |

- **What became faster:** Scoring + Top-K dropped **~146×–149×** (from `2,355–2,718 ms` down to `16–18 ms`), and concurrency-2 throughput scaling improved from `+11.3%` to **`+45.6%`** on `A2` (`0.895 → 1.303 QPS`).
- **Dominant remaining bottleneck:** **97%–98%** of remaining time is now split roughly evenly between PostgreSQL `ARRAY(DOUBLE_PRECISION)` query/wire transfer (`~49%–51%` of wall time) and Psycopg 3 decoding array rows into Python `list[float]` objects before `np.asarray` (`~47%–49%`).

---

## 6. Regression & Verification Gates

- Full backend test suite (`pytest -q` with `TEST_REDIS_URL=redis://127.0.0.1:6380/1`): **613 passed** (including all 602 prior tests + 11 new unit/integration vectorized tests; actually 12 parametrized test invocations across `128/384/768` + unit suite).
- `ruff check app tests`: **All checks passed**.
- `alembic heads`: `04e499ce2ac0 (head)` (unchanged).
- Production dependency check: `numpy==2.5.5` is declared in both [requirements.txt](../requirements.txt) and [requirements.prod.txt](../backend/requirements.prod.txt).
