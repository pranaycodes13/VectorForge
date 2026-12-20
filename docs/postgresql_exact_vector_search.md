# PostgreSQL-Side Exact Vector Search Experiment (`pgvector`)

**Milestone:** VectorForge Step 15.6.16B  
**Date:** 2026-12-17  
**Status:** Experimental Benchmark Completed (Production search code untouched; no ANN indexes created)

---

## 1. Purpose & Environment

This document records the dataset transfer and exact brute-force cosine search comparison between VectorForge's Python/NumPy exact search (`VectorSearchService.search`, Step 15.6.15) and PostgreSQL-side exact search using the `pgvector` `<=>` cosine distance operator inside a dedicated, isolated PostgreSQL 17.12 container.

- **Source Database (Read-Only):** `vectorforge_benchmark` on `vectorforge-postgres` (`127.0.0.1:5435`), accessed via `vectorforge_benchmark_app` inside `BEGIN READ ONLY` transactions.
- **Destination Database (Experiment Only):** `vectorforge_pgvector_experiment` on `vectorforge-pgvector-experiment` (`127.0.0.1:5436`), schema `pgvector_experiment`.
  - **Container Image:** `pgvector/pgvector:1.0.0-pg17` (`sha256:5b07d56d9dff59b4dcfa6bb385f1870c9c4a2f30389bab4444e8d361e0739061`)
  - **PostgreSQL / Extension:** PostgreSQL `17.12`, `vector` `1.0.0`
  - **Roles:** `vectorforge_pgvector_admin` (schema/table owner used strictly for table creation & transfer), `vectorforge_pgvector_app` (SELECT-only query role verified with 12/12 `INSERT`/`UPDATE`/`DELETE` denials)
  - **Container Limits:** `512 MiB` memory limit, `128 MiB` shared memory, isolated bridge network `vectorforge-pgvector-experiment-net`, dedicated volume `vectorforge-pgvector-experiment-data`.

---

## 2. Bounded Dataset Transfer & `float64 → float32` Conversion

Implemented in `scripts/transfer_vectors_to_pgvector.py` with separate source (`127.0.0.1:5435`) and destination (`127.0.0.1:5436`) connections, server-side cursor fetching at `batch_size = 250`, and per-batch commits:

- **Schema Design:** Dimension-specific tables (`vectors_16`, `vectors_128`, `vectors_384`, `vectors_768`) with `collection_name TEXT COLLATE "C"`, `vector_id TEXT COLLATE "C"`, `embedding vector(D)`, and composite `PRIMARY KEY (collection_name, vector_id)`. No embedding or ANN indexes were created.
- **Transferred Counts (`22,008` total, `0` rejected):**
  - `bench_tie_fixture` (`16`d): `8`
  - `bench_a1_1k_128` (`128`d): `1,000`
  - `bench_a2_5k_128` (`128`d): `5,000`
  - `bench_a3_10k_128` (`128`d): `10,000`
  - `bench_b1_2k_128` (`128`d): `2,000`
  - `bench_b2_2k_384` (`384`d): `2,000`
  - `bench_b3_2k_768` (`768`d): `2,000`
- **Quantization Behavior:** Because `pgvector` `vector` stores IEEE-754 `float32`, each `float64` element was converted to `np.float32`, formatted cleanly, and bound via SQL parameters (`$1::vector(D)`). Across all six normal datasets, per-element quantization error stayed within `[1.098e-15, 2.375e-07]` absolute (`mean ~1.71e-08`, max relative `5.959e-08`). Both source `float64` and destination `float32` SHA-256 dataset checksums are recorded in [pgvector_transfer_manifest.json](../benchmarks/results/pgvector_exact_2026-12-17/pgvector_transfer_manifest.json).

---

## 3. Exact Search Query & Proof of Exhaustive Execution

Benchmark execution in `scripts/benchmark_pgvector_exact.py` ran parameterized Top-K queries:

```sql
SELECT vector_id, (embedding <=> %s::vector(D)) AS distance
FROM pgvector_experiment.vectors_<D>
WHERE collection_name = %s
ORDER BY (embedding <=> %s::vector(D)) ASC, vector_id ASC
LIMIT %s;
```

- `pg_indexes` confirms only primary-key B-tree indexes exist on `(collection_name, vector_id)`.
- `EXPLAIN (ANALYZE, BUFFERS, SETTINGS, FORMAT JSON)` plans on A1, A3, B2, and B3 show `Seq Scan` or `Bitmap Heap Scan` evaluating **100% of collection vectors**, followed by `Limit` -> `Sort (top-N heapsort, 26 kB Memory)` with `0` shared reads and `0` temp blocks. See [pgvector_query_plans.md](../benchmarks/results/pgvector_exact_2026-12-17/pgvector_query_plans.md).

---

## 4. Three-Way Precision Verification

Comparing **Reference A** (NumPy `float64` exact), **Reference B** (NumPy `float32`-quantized inputs with `float64` accumulation), and **Reference C** (PostgreSQL `<=>` exact) over 10 deterministic queries per dataset (`K = 10` on A1–B3, `K = 50` on A3/B3) plus `bench_tie_fixture`:

- **Recall & Rank Agreement:** `Recall@10 = 1.0`, `Recall@50 = 1.0`, **0 quantization rank inversions**, and **10 / 10 exact rank-order matches** across every benchmark dataset (`max_abs_diff <= 7.411e-08` vs `float64`, `<= 7.187e-08` vs `float32` oracle).
- **Deterministic Ties (`bench_tie_fixture`):** Exact ID match with `max_abs_diff = 0.0`.
- **Behavioral Edge Cases:**
  - `pgvector` `<=>` returns `NaN` on exact zero-vector inputs or vectors whose components underflow `float32` (`1e-200` → `0.0`). VectorForge's application validator preserves `1e-200` in `float64` and explicitly rejects true zero vectors with `VectorValidationError`.
  - Both systems reject non-finite `NaN` and `Inf` inputs (`DataError` in PostgreSQL).

---

## 5. Performance & Resource Results

Full tables appear in [pgvector_exact_comparison.md](../benchmarks/results/pgvector_exact_2026-12-17/pgvector_exact_comparison.md). Key findings:

- **Latency & Throughput (`K = 10` sequential):** PostgreSQL `<=>` delivered **5.415 ms to 13.648 ms p50** (`69.7 to 184.5 QPS`) versus VectorForge's **183.573 ms to 1,962.557 ms p50** (`0.502 to 5.285 QPS`) — a **32.66× to 219.25× speedup** (`96.9%` to `99.5%` latency reduction).
- **Why:** VectorForge transfers every `float64[]` vector over TCP/Psycopg on each query (`1.7–2.0 s` I/O + deserialization at `10k×128` or `2k×768`), whereas PostgreSQL scores vectors in native C inside shared buffers and returns only `K` `(vector_id, distance)` rows.
- **Top-K & Concurrency:** Latency stays nearly flat from `K = 10` to `K = 100` (`~10 ms` on 10k rows). At concurrency `C = 2`, PostgreSQL pgvector sustains **127.4 QPS** (A2) and **124.1 QPS** (B3), versus `1.42` and `0.57 QPS` for Python-side search.
- **Memory & Storage:** `vectorforge-pgvector-experiment` used **64.99 MiB → 67.6 MiB** out of its `512 MiB` limit (`13.20%`) with `30 MB` total database size (`22,008` vectors, `vectors_768` TOASTed). Python client RSS stayed at `90–147 MiB` vs `168–232 MiB` for VectorForge search.

---

## 6. Limitations & Trade-Offs

1. **`float32` Dynamic Range & Precision:** `pgvector`'s standard `vector` stores `float32`, sacrificing sub-`1e-38` magnitude fidelity (`1e-200` underflows to zero) and introducing `~1e-8` cosine distance deltas relative to `float64`.
2. **Zero-Vector Semantics:** Unfiltered zero vectors yield `NaN` in exact `<=>` queries instead of throwing an error, requiring application-level validation at ingestion and query time if VectorForge's `VectorValidationError` contract is to be preserved.
3. **TOAST Read Amplification (`D = 768`):** Vectors ≥ ~500 dims exceed inline heap tuple size and spill to TOAST (`6,042` buffer hits at `2k × 768`), making `2k × 768` slower (`13.6 ms`) than `10k × 128` (`9.7 ms`).
4. **No Multi-Tenant Row Filtering / Snapshot Architecture in Experiment Table:** The experiment queried simplified `pgvector_experiment.vectors_<D>` tables rather than VectorForge's normalized `tenants` / `collections` / `vectors` JSON-metadata schema and `REPEATABLE READ` repository lifecycle.

---

## 7. Recommended Next Step

**Database-side exact `pgvector` search is decisively viable** and eliminates the primary serialization bottleneck at 1k–10k+ scale before approximate ANN (`HNSW` / `IVFFlat`) becomes necessary. Recommended next step: **Draft an Architecture Decision Record & Dual-Path Integration Plan (Step 15.6.17)** evaluating:
- Migrating storage or adding a synchronized `pgvector` `vector` (or `halfvec`/`float8[]` compatibility fallback) path behind a repository interface while keeping zero-vector/finite ingestion validation, tenant isolation, and `REPEATABLE READ` snapshot semantics intact.
- Confirming whether target customer embeddings are safe under `float32` precision bounds before replacing `float64` in production.
