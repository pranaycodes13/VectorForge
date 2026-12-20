# VectorForge Exact Search Benchmark Comparison: Python Vectorized (float64) vs PostgreSQL pgvector (float32)

**Run Date:** 2026-12-17  
**Random Seed:** `20261215` (same deterministic queries and datasets as Step 15.6.13 / Step 15.6.15)  
**Comparison Scope:** Paired, alternating execution of Path A (`VectorSearchService.search` against `vectorforge_benchmark` on `127.0.0.1:5435`) and Path B (PostgreSQL exact `<=>` Top-K query against `vectorforge_pgvector_experiment` on `127.0.0.1:5436`).

---

## 1. Sequential Exact Search Performance (`K = 10`, 15 Measured Queries, 3 Warm-ups)

### Scenario A — Vector Count Scaling (`Dimension = 128`)

| Scenario | Collection | Vectors × Dim | VectorForge p50 (ms) | VectorForge p95 (ms) | VectorForge Mean (ms) | VectorForge QPS | pgvector p50 (ms) | pgvector p95 (ms) | pgvector Max (ms) | pgvector Mean (ms) | pgvector Stdev (ms) | pgvector QPS | Speedup (p50) | Latency Reduction |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| **A1** | `bench_a1_1k_128` | 1,000 × 128 | 183.573 | 211.019 | 189.220 | 5.285 | 5.620 | 6.995 | 7.287 | 5.662 | 0.936 | 176.568 | **32.664×** | -96.94% |
| **A2** | `bench_a2_5k_128` | 5,000 × 128 | 872.533 | 922.439 | 866.435 | 1.154 | 9.150 | 17.697 | 27.057 | 10.251 | 4.959 | 97.538 | **95.359×** | -98.95% |
| **A3** | `bench_a3_10k_128` | 10,000 × 128 | 1,688.429 | 1,864.677 | 1,709.082 | 0.585 | 9.713 | 10.482 | 10.974 | 9.543 | 0.723 | 104.774 | **173.832×** | -99.42% |

### Scenario B — Dimension Scaling (`Vectors = 2,000`)

| Scenario | Collection | Vectors × Dim | VectorForge p50 (ms) | VectorForge p95 (ms) | VectorForge Mean (ms) | VectorForge QPS | pgvector p50 (ms) | pgvector p95 (ms) | pgvector Max (ms) | pgvector Mean (ms) | pgvector Stdev (ms) | pgvector QPS | Speedup (p50) | Latency Reduction |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| **B1** | `bench_b1_2k_128` | 2,000 × 128 | 347.632 | 404.998 | 354.389 | 2.822 | 7.182 | 9.416 | 9.953 | 7.091 | 1.718 | 140.995 | **48.403×** | -97.93% |
| **B2** | `bench_b2_2k_384` | 2,000 × 384 | 1,187.228 | 1,325.248 | 1,198.041 | 0.835 | 5.415 | 6.475 | 6.613 | 5.419 | 0.711 | 184.495 | **219.248×** | -99.54% |
| **B3** | `bench_b3_2k_768` | 2,000 × 768 | 1,962.557 | 2,135.221 | 1,992.830 | 0.502 | 13.648 | 18.120 | 19.605 | 14.352 | 2.247 | 69.670 | **143.798×** | -99.30% |

*Note: Only 15 measured queries are executed per sequential scenario; p99 is intentionally omitted.*

---

## 2. Top-K Scaling (`K = 10, 50, 100`, 8 Measured Queries, 2 Warm-ups)

| Dataset | K | VectorForge p50 (ms) | pgvector p50 (ms) | pgvector QPS | Speedup (p50) |
|---|---:|---:|---:|---:|---:|
| **A3** (`10,000 × 128`) | 10 | 1,689.568 | 10.014 | 92.030 | **168.721×** |
| **A3** (`10,000 × 128`) | 50 | 1,663.317 | 10.503 | 96.366 | **158.366×** |
| **A3** (`10,000 × 128`) | 100 | 1,708.187 | 9.924 | 99.430 | **172.127×** |
| **B3** (`2,000 × 768`) | 50 | 2,238.919 | 12.658 | 72.954 | **176.878×** |

Both engines show near-constant latency across `K = 10..100` because exhaustive distance scoring dominates Top-K heap maintenance.

---

## 3. Bounded Concurrency (`C = 1` vs `C = 2`, 16 Measured Requests)

| Dataset | Concurrency | VectorForge p50 (ms) | VectorForge QPS | pgvector p50 (ms) | pgvector QPS | Speedup (p50) |
|---|---:|---:|---:|---:|---:|---:|
| **A2** (`5,000 × 128`) | 1 | 840.413 | 1.182 | 8.868 | 114.971 | **94.769×** |
| **A2** (`5,000 × 128`) | 2 | 1,402.115 | 1.418 (+20.0%) | 11.693 | 127.406 (+10.8%) | **119.911×** |
| **B3** (`2,000 × 768`) | 1 | 2,122.200 | 0.470 | 12.894 | 77.461 | **164.588×** |
| **B3** (`2,000 × 768`) | 2 | 3,432.982 | 0.574 (+22.1%) | 15.408 | 124.075 (+60.2%) | **222.805×** |

At `C = 2`, PostgreSQL exact pgvector sustains **124–127 QPS** while Python-side `VectorSearchService` delivers **0.57–1.42 QPS** due to row serialization and Python-process CPU/memory overhead.

---

## 4. Three-Way Numerical Precision Comparison (Ref A Float64 vs Ref B Float32 vs Ref C pgvector)

Tested with 10 deterministic queries per dataset (`K = 10` on all 6 datasets, plus `K = 50` on A3 and B3) and the 8-vector `bench_tie_fixture`:

| Dataset / K | pgvector vs Ref A (Float64) Recall | pgvector vs Ref A Exact Order Matches | pgvector vs Ref A Max Abs Diff | pgvector vs Ref B (Float32 Oracle) Max Abs Diff | Ref B vs Ref A Quantization Inversions |
|---|---:|---:|---:|---:|---:|
| `bench_tie_fixture` (`K=8`) | 1.0 | Match (`exact_order_match: true`) | 0.0 | — | — |
| **A1** (`1k × 128`, `K=10`) | 1.0 | 10 / 10 | 3.446e-08 | ≤ 7.187e-08 | 0 |
| **A2** (`5k × 128`, `K=10`) | 1.0 | 10 / 10 | 5.235e-08 | ≤ 7.187e-08 | 0 |
| **A3** (`10k × 128`, `K=10`) | 1.0 | 10 / 10 | 7.411e-08 | ≤ 7.187e-08 | 0 |
| **A3** (`10k × 128`, `K=50`) | 1.0 | 10 / 10 | 7.411e-08 | ≤ 7.187e-08 | 0 |
| **B1** (`2k × 128`, `K=10`) | 1.0 | 10 / 10 | 4.097e-08 | ≤ 7.187e-08 | 0 |
| **B2** (`2k × 384`, `K=10`) | 1.0 | 10 / 10 | 3.968e-08 | ≤ 7.187e-08 | 0 |
| **B3** (`2k × 768`, `K=10`) | 1.0 | 10 / 10 | 2.338e-08 | ≤ 7.187e-08 | 0 |
| **B3** (`2k × 768`, `K=50`) | 1.0 | 10 / 10 | 2.773e-08 | ≤ 7.187e-08 | 0 |

### Edge-Case Comparison

- `identical_cosine`: `0.0`
- `orthogonal_cosine`: `1.0`
- `opposite_cosine`: `2.0`
- `small_1e_20_cosine`: `0.0` (matches expected normalized direction)
- `underflow_1e_200_to_float32_zero_cosine`: `"nan"` (float32 underflows `1e-200` to zero; float64 preserves magnitude)
- `zero_vector_pgvector_exact_result`: `"nan"` (whereas VectorForge application validation raises `VectorValidationError: Cosine distance is undefined for zero vectors`)
- `nan_rejected` / `inf_rejected`: `DataError` raised by PostgreSQL/pgvector

---

## 5. Resource & Storage Summary

- **pgvector container (`vectorforge-pgvector-experiment`, 512 MiB limit):** `64.99 MiB / 512 MiB` (`12.69%`) before benchmark → `67.6 MiB / 512 MiB` (`13.20%`) after benchmark.
- **Original PostgreSQL (`vectorforge-postgres`):** `153.2 MiB / 3.782 GiB` (`3.96%`) before → `156.3 MiB / 3.782 GiB` (`4.04%`) after.
- **Benchmark Client Python RSS:** `90.34–99.19 MiB` during sequential pgvector queries, `146.8 MiB` peak during B3 `C = 2` (vs `168.36 MiB` sequential / `231.86 MiB` concurrent for VectorForge Python-side search).
- **Destination Database Size (`22,008` vectors):** `31,594,163` bytes (`30 MB`) after transfer; `31,692,467` bytes (`30 MB`) after benchmark (`vectors_16`: `32,768` B; `vectors_128`: `11,476,992` B; `vectors_384`: `3,424,256` B; `vectors_768`: `8,617,984` B including TOAST).
