# pgvector Exact Cosine Search — Query Plans & Execution Analysis

**Run Date:** 2026-12-17  
**Target Database:** `vectorforge_pgvector_experiment` (`127.0.0.1:5436`, PostgreSQL 17.12, `pgvector` 1.0.0)  
**Schema:** `pgvector_experiment`  
**Role:** `vectorforge_pgvector_app` (SELECT-only)

---

## 1. Exactness & No-ANN Index Verification (`pg_indexes`)

Inspection of `pg_indexes` across all four experimental tables confirms that **no vector indexes (`hnsw`, `ivfflat`, or any operator-class index on `embedding`) exist**. Only the composite primary key B-tree indexes exist:

- `vectors_16_pkey`: `USING btree (collection_name, vector_id)`
- `vectors_128_pkey`: `USING btree (collection_name, vector_id)`
- `vectors_384_pkey`: `USING btree (collection_name, vector_id)`
- `vectors_768_pkey`: `USING btree (collection_name, vector_id)`

All queries execute with default PostgreSQL session `Settings: {}` (no GUC overrides or plan forcing).

---

## 2. Parameterized SQL Pattern

Every benchmark query follows the deterministic Top-K exact cosine pattern:

```sql
SELECT
    vector_id,
    (embedding <=> $1::vector(D)) AS distance
FROM pgvector_experiment.vectors_<D>
WHERE collection_name = $2
ORDER BY
    (embedding <=> $1::vector(D)) ASC,
    vector_id ASC
LIMIT $3;
```

- `collection_name` and `vector_id` use `COLLATE "C"` so PostgreSQL ASCII/code-point sorting matches Python `str` ordering identically.
- No full collection vector arrays are transferred to Python; only the final `LIMIT K` `(vector_id, distance)` pairs leave PostgreSQL.

---

## 3. Captured `EXPLAIN (ANALYZE, BUFFERS, SETTINGS, FORMAT JSON)` Summary

Representative queries (`K = 10`, query index `0`) captured during the benchmark run:

| Scenario | Collection | Rows Evaluated | Table Rows Removed by Filter | Scan Node | Sort Node | Shared Hit Blocks | Shared Read / Temp Blocks | Planning Time (ms) | Execution Time (ms) |
|---|---|---:|---:|---|---|---:|---:|---:|---:|
| **A1** (`1,000 × 128`) | `bench_a1_1k_128` | 1,000 | 0 | `Bitmap Heap Scan` (`Exact Heap Blocks=72`) via `Bitmap Index Scan` on `vectors_128_pkey` | `top-N heapsort` (`26 kB` Memory) | 79 exec (+59 plan) | 0 / 0 | 0.547 | 0.675 |
| **A3** (`10,000 × 128`) | `bench_a3_10k_128` | 10,000 | 8,000 | `Seq Scan` on `vectors_128` | `top-N heapsort` (`26 kB` Memory) | 1,286 | 0 / 0 | 0.080 | 8.003 |
| **B2** (`2,000 × 384`) | `bench_b2_2k_384` | 2,000 | 0 | `Seq Scan` on `vectors_384` | `top-N heapsort` (`26 kB` Memory) | 400 (+28 plan) | 0 / 0 | 0.220 | 1.728 |
| **B3** (`2,000 × 768`) | `bench_b3_2k_768` | 2,000 | 0 | `Seq Scan` on `vectors_768` | `top-N heapsort` (`26 kB` Memory) | 6,042 (+28 plan) | 0 / 0 | 0.276 | 9.770 |

---

## 4. Plan Observations & Physical Insights

1. **Exhaustive Candidate Evaluation Proven:**
   - Every plan computes `(embedding <=> query::vector(D))` across **all eligible vectors** in the requested collection (`Actual Rows = 1,000` for A1; `10,000` for A3; `2,000` for B2 and B3) before selecting the top 10.
   - Zero ANN index scans (`Index Scan` using HNSW/IVFFlat) appear anywhere in the plan tree.
2. **Bounded Top-N Heapsort in C:**
   - Every query uses PostgreSQL `Limit (Actual Rows=10)` over `Sort (Sort Method="top-N heapsort", Sort Space Used=26 kB Memory)` with key `((embedding <=> '...'::vector(D))), vector_id COLLATE "C"`.
   - Zero temporary disk spills (`Temp Blocks = 0`) and zero disk misses (`Shared Read Blocks = 0`; entire working set fit inside PostgreSQL shared buffers / container memory).
3. **Why A1 Used Bitmap Heap Scan While A3 Used Seq Scan:**
   - `vectors_128` contains `18,000` total rows (`bench_a1_1k_128`: 1,000; `bench_b1_2k_128`: 2,000; `bench_a2_5k_128`: 5,000; `bench_a3_10k_128`: 10,000).
   - At `5.56%` selectivity (`bench_a1_1k_128`, 1,000 of 18,000), the PostgreSQL planner chose a `Bitmap Index Scan` on `vectors_128_pkey` + `Bitmap Heap Scan` (`72` heap blocks, `0.675 ms`).
   - At `55.56%` selectivity (`bench_a3_10k_128`, 10,000 of 18,000), the planner switched to a sequential table scan with `collection_name = 'bench_a3_10k_128'` filter (`Rows Removed by Filter = 8,000`, `1,286` heap blocks, `8.003 ms`) because reading >55% of pages sequentially is cheaper than bitmap heap lookups.
4. **TOAST Overhead on High-Dimensional Vectors (`B3`, `2,000 × 768`):**
   - A 768-dimensional float32 `pgvector` value is `~3,080` bytes (`4 * 768 + 8` header), exceeding PostgreSQL's `~2 KB` inline tuple threshold (`TOAST_TUPLE_THRESHOLD`).
   - Consequently, `vectors_768` out-of-line TOAST storage triggers `6,042` shared buffer hits (`9.770 ms` execution) compared with `400` shared buffer hits for inline `384`-dimensional tuples (`1.728 ms`), explaining why `B3` (`2k × 768`) took longer than `A3` (`10k × 128`, `1,286` hits, `8.003 ms`) despite having 5× fewer rows.
