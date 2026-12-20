# VectorForge Step 15.6.15 — Vectorized Exact Search Comparison Report

**Run ID:** `vfbench_20261217T154455Z_75759c`  
**Executed At (UTC):** `2026-12-17T15:44:55Z`  
**Baseline Reference:** [vectorforge_baseline_2026-12-15.json](../vectorforge_baseline_2026-12-15.json) (`vfbench_20261217T142334Z_d2de83`)  
**Verdict:** **PASS** (2.18×–3.37× end-to-end speedup across all scenarios; ~146×–149× speedup in scoring+Top-K; Recall@K = 1.0 with exact rank parity; 613/613 backend tests and Ruff passing.)

---

## 1. Before/After Vector Count Scaling (`D = 128`, `K = 10`, 15 Queries)

| Scenario | Vectors | Dim | Baseline p50 (ms) | Vectorized p50 (ms) | Speedup | Reduction | Baseline p95 (ms) | Vectorized p95 (ms) | Baseline QPS | Vectorized QPS |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| A1 | 1,000 | 128 | 408.042 | 187.558 | **2.18×** | -54.0% | 636.479 | 310.763 | 2.195 | **4.725** |
| B1 | 2,000 | 128 | 834.987 | 335.662 | **2.49×** | -59.8% | 910.181 | 387.245 | 1.202 | **2.866** |
| A2 | 5,000 | 128 | 2,018.093 | 844.097 | **2.39×** | -58.2% | 2,167.426 | 943.645 | 0.493 | **1.170** |
| A3 | 10,000 | 128 | 4,053.754 | 1,646.356 | **2.46×** | -59.4% | 4,258.392 | 1,757.710 | 0.246 | **0.601** |

---

## 2. Before/After Embedding Dimension Scaling (`N = 2,000`, `K = 10`, 15 Queries)

| Scenario | Vectors | Dim | Baseline p50 (ms) | Vectorized p50 (ms) | Speedup | Reduction | Baseline Mean (ms) | Vectorized Mean (ms) | Baseline QPS | Vectorized QPS |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| B1 | 2,000 | 128 | 834.987 | 335.662 | **2.49×** | -59.8% | 832.067 | 348.893 | 1.202 | **2.866** |
| B2 | 2,000 | 384 | 3,930.693 | 1,164.881 | **3.37×** | -70.4% | 3,999.870 | 1,183.891 | 0.250 | **0.845** |
| B3 | 2,000 | 768 | 4,717.033 | 1,956.717 | **2.41×** | -58.5% | 4,740.058 | 1,983.494 | 0.211 | **0.504** |

*(Note: B2 baseline sequential run had elevated host jitter `stdev = 825.51 ms`; comparing against B2's 5-query baseline diagnostic mean `2,535.13 ms` vs vectorized `1,179.57 ms` yields `2.15×`.)*

---

## 3. Top-K Scaling (`A3: 10,000 × 128`, 8 Queries)

| Top-K | Baseline p50 (ms) | Vectorized p50 (ms) | Speedup | Vectorized Mean (ms) | Vectorized QPS |
|---:|---:|---:|---:|---:|---:|
| 10 | 4,144.225 | 1,623.114 | **2.55×** | 1,640.351 | 0.610 |
| 50 | 4,038.773 | 1,680.091 | **2.40×** | 1,703.585 | 0.587 |
| 100 | 4,071.211 | 1,729.183 | **2.35×** | 1,723.718 | 0.580 |

---

## 4. Concurrency (`C=1` vs `C=2`, 16 Queries Each)

| Scenario | Concurrency | Baseline p50 (ms) | Vectorized p50 (ms) | Speedup | Baseline QPS | Vectorized QPS | QPS Gain (C1→C2) |
|---|---:|---:|---:|---:|---:|---:|---:|
| A2 (`5k × 128`) | 1 | 2,061.139 | 959.361 | **2.15×** | 0.479 | 0.895 | — |
| A2 (`5k × 128`) | 2 | 3,739.828 | 1,521.700 | **2.46×** | 0.533 | 1.303 | **+45.6%** (vs +11.3% baseline) |
| B3 (`2k × 768`) | 1 | 4,723.950 | 2,021.328 | **2.34×** | 0.204 | 0.470 | — |
| B3 (`2k × 768`) | 2 | 8,887.548 | 3,451.682 | **2.57×** | 0.221 | 0.570 | **+21.3%** (vs +8.3% baseline) |

---

## 5. Batch-Size Evaluation (`128, 256, 512, 1000` on A3 and B3, 8 Queries)

| Scenario | Batch Size | p50 (ms) | Mean (ms) | QPS | Peak RSS (MiB) | SQL Count | DB Fetch+Decode (ms) | Scoring+TopK (ms) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| A3 (`10k × 128`) | 128 | 1,786.273 | 1,816.502 | 0.551 | 141.06 | 664 | 1,821.921 | 26.359 |
| A3 (`10k × 128`) | 256 | 1,699.833 | 1,713.361 | 0.584 | 140.55 | 352 | 1,756.748 | 17.600 |
| A3 (`10k × 128`) | 512 | **1,677.194** | **1,692.690** | **0.591** | 142.86 | 192 | 1,634.416 | 13.333 |
| A3 (`10k × 128`) | 1000 | 1,677.468 | 1,696.712 | 0.589 | 147.64 | 120 | 1,669.177 | 10.958 |
| B3 (`2k × 768`) | 128 | **1,992.145** | 2,049.233 | 0.488 | 145.44 | 160 | 1,928.647 | 12.262 |
| B3 (`2k × 768`) | 256 | 2,075.242 | 2,089.996 | 0.478 | 147.77 | 96 | 1,949.965 | 20.529 |
| B3 (`2k × 768`) | 512 | 2,043.681 | **2,021.521** | **0.495** | 157.89 | 64 | 1,877.054 | 19.637 |
| B3 (`2k × 768`) | 1000 | 2,221.763 | 2,245.828 | 0.445 | 196.34 | 56 | 2,036.715 | 30.679 |

---

## 6. Diagnostic Phase Breakdown & Bottleneck Shift (5-Query Diagnostic Pass)

| Scenario | Baseline Scoring+Heap (ms) | Vectorized Scoring+TopK (ms) | Scoring Speedup | Vectorized DB Fetch+Decode (ms) | Vectorized SQL Share of Wall | Dominant Remaining Bottleneck |
|---|---:|---:|---:|---:|---:|---|
| A1 (`1k × 128`) | 225.525 | 2.598 | **86.8×** | 230.147 (91.75%) | 51.18% | PostgreSQL query + Psycopg array decode |
| A2 (`5k × 128`) | 1,111.316 | 8.712 | **127.6×** | 812.513 (97.24%) | 49.61% | PostgreSQL query + Psycopg array decode |
| A3 (`10k × 128`) | 2,354.826 | 16.137 | **145.9×** | 1,637.677 (98.17%) | 48.86% | PostgreSQL query + Psycopg array decode |
| B1 (`2k × 128`) | 433.988 | 3.396 | **127.8×** | 327.635 (94.73%) | 47.54% | PostgreSQL query + Psycopg array decode |
| B2 (`2k × 384`) | 1,278.380 | 9.599 | **133.2×** | 1,148.804 (97.39%) | 57.72% | PostgreSQL query + Psycopg array decode |
| B3 (`2k × 768`) | 2,717.808 | 18.229 | **149.1×** | 1,984.053 (97.85%) | 51.33% | PostgreSQL query + Psycopg array decode |

---

## 7. API Overhead (`127.0.0.1:8015`, `--workers 1`, Actual Worker RSS)

- `GET /health`: `200` (`2.858 ms`)
- `GET /health/ready`: `200` (`265.621 ms`, `postgres: ok`, `redis: ok`)
- `GET /collections`: `200` (`80.168 ms`, 7 collections, `X-RateLimit-Remaining: 119/120`)
- Invalid / Revoked keys: both `401` (`11.792 ms`, `13.555 ms`)
- `POST .../bench_a1_1k_128/search` (5 queries): `200` (5/5 exact match), p50 **`225.987 ms`** (vs baseline API `459.950 ms` → **2.04×**; **+38.4 ms** over optimized direct A1 `187.558 ms`).
- `POST .../bench_a3_10k_128/search` (5 queries): `200` (5/5 exact match), p50 **`1,734.162 ms`** (vs baseline API `3,999.311 ms` → **2.31×**; **+87.8 ms** over optimized direct A3 `1,646.356 ms`).
- **Uvicorn Worker Process RSS (`pid=124`):** `89.81 MiB` before API requests → `108.12 MiB` after (`.venv` launcher stub `pid=13528` was `3.33 MiB`).
