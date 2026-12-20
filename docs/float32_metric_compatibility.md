# VectorForge — Euclidean, Manhattan & Cosine `float32` Compatibility Report (Step 15.6.18)

**Date:** 2026-12-17  
**Baseline Databases:** `vectorforge_benchmark` (`127.0.0.1:5435`, read-only `double precision[]`) vs `vectorforge_pgvector_experiment` (`127.0.0.1:5436`, `pgvector 1.0.0`, PostgreSQL `17.12`, SELECT-only `vectorforge_pgvector_app`)  
**Scope:** Numerical parity and boundary validation only. Production code, migrations, schemas, and original datasets untouched.

---

## 1. Existing VectorForge `float64` Semantics (Audited in Source)

Inspection of [distance.py](../backend/app/core/distance.py), [vector.py](../backend/app/core/vector.py), [validation.py](../backend/app/indexing/validation.py), [search_service.py](../backend/app/services/search_service.py), and [search.py](../backend/app/api/schemas/search.py) confirms:

- **Supported Public Metrics:** `cosine`, `euclidean`, `manhattan` (all `float64`). Stored vectors are **never normalized** on write.
- **Insertion (`Vector.__post_init__`):** Accepts any non-empty finite `float64` values (`1e-200`, `1e200`, and exact all-zero vectors `[0,...,0]` are all valid to store). Rejects booleans, non-numeric values, empty vectors, `NaN`, and `Inf` (`VectorValidationError` → HTTP `422`).
- **Cosine:** Scales both query and candidate rows by `max(abs(x))` to stay numerically stable from `1e-200` up to `1e200`. Explicitly rejects all-zero queries **and** all-zero candidate vectors (`VectorValidationError` → HTTP `422`).
- **Euclidean & Manhattan:** Compute `np.linalg.norm(matrix - q_arr, axis=1)` and `np.sum(np.abs(matrix - q_arr), axis=1)` in `float64`. **Zero queries and zero candidates are permitted**; overflow beyond `float64` raises `VectorValidationError` (`422`).

---

## 2. Three-Metric Parity on Existing Benchmark Datasets (`A1`–`B3` + Tie Fixture)

Using identical deterministic queries (seed `20261215`, `10` queries per dataset, `K=10` on `A1`–`B3` plus `K=50` on `A3`/`B3`) and authoritative source `float64` arrays from `vectorforge_benchmark`:

| Metric | `pgvector` Operator | Datasets Tested (`K=10`, `A3/B3 K=50`) | Min Recall@K (vs f64 & f32) | Exact Order Matches | Rank Inversions | Max Abs Diff vs `float64` | Max Rel Diff vs `float64` | Tie Fixture Match |
|---|---|---:|---:|---:|---:|---:|---:|---|
| **Cosine** | `<=>` | 6 datasets (8 runs) | **1.0** | **80 / 80** | **0** | `7.411e-08` (`A3`) | `1.036e-07` (`A3`) | **Exact Match** (`0.0` diff) |
| **Euclidean** | `<->` | 6 datasets (8 runs) | **1.0** | **80 / 80** | **0** | `3.436e-06` (`B3 K=50`) | `9.524e-08` (`B3 K=50`) | **Exact Match** (`0.0` diff) |
| **Manhattan** | `<+>` | 6 datasets (8 runs) | **1.0** | **80 / 80** | **0** | `1.623e-04` (`B3 K=50`) | `1.983e-07` (`B3 K=50`) | **Exact Match** (`0.0` diff) |

- **Quantization vs Operator Accumulation:** In every run, `float32_vs_float64` quantization alone accounted for only `~1e-9`–`1e-8` relative error (`max 1.288e-08` rel), whereas `pgvector`’s `float32` accumulation loop accounted for `~5e-8`–`2e-7` relative error. On normally distributed N(0,1) embeddings, zero ranking inversions occurred across all 240 `(dataset, metric, query)` evaluations.

Full per-dataset metrics are saved in [metric_ranking_comparison.csv](../benchmarks/results/metric_precision_2026-12-17/metric_ranking_comparison.csv), [euclidean_parity.json](../benchmarks/results/metric_precision_2026-12-17/euclidean_parity.json), [manhattan_parity.json](../benchmarks/results/metric_precision_2026-12-17/manhattan_parity.json), and [cosine_compatibility.json](../benchmarks/results/metric_precision_2026-12-17/cosine_compatibility.json).

---

## 3. `Float32` Boundaries & Numerical Edge-Case Matrix

From [benchmark_float32_boundaries.py](../scripts/benchmark_float32_boundaries.py) ([float32_boundary_results.json](../benchmarks/results/metric_precision_2026-12-17/float32_boundary_results.json)):

- **IEEE-754 `float32` Limits:** `max = 3.4028234663852886e+38`, `min_normal = 1.1754943508222875e-38`, `true_min_subnormal = 1.401298464324817e-45`, `eps = 1.1920928955078125e-07`, `max_ulp = 2.028240960365167e+31`.
- **Subnormals:** Nonzero subnormals (`1.401e-45` through `5.877e-39`) remain nonzero when cast to PostgreSQL `vector`; `0.5 * FLT_TRUE_MIN` rounds to `0.0` (ties-to-even), while `0.51 * FLT_TRUE_MIN` rounds up to `FLT_TRUE_MIN`.

### Direct `pgvector 1.0.0` Operator Behavior vs VectorForge `float64`

| Fixture Category | Cosine (VF vs `pgvector <=>`) | Euclidean (VF vs `pgvector <->`) | Manhattan (VF vs `pgvector <+>`) |
|---|---|---|---|
| Identical `[1,2,3]` | `0.0` vs `0.0` | `0.0` vs `0.0` | `0.0` vs `0.0` |
| Orthogonal / Opposite | `1.0` / `2.0` match | `1.41421` / `2.0` match | `2.0` / `2.0` match |
| **Zero Query** `[0,0,0]` vs `[1,2,3]` | `422 VectorValidationError` vs **`nan`** | `3.74166` vs `3.74166` | `6.0` vs `6.0` |
| **Zero Candidate** `[1,2,3]` vs `[0,0,0]` | `422 VectorValidationError` vs **`nan`** | `3.74166` vs `3.74166` | `6.0` vs `6.0` |
| Small Normal `1e-20` | `0.5527864` vs `0.5527877` | `2e-20` vs `2.0000016e-20` | `2e-20` vs `1.9999999e-20` |
| **Subnormal** `4*FLT_TRUE_MIN` vs `8*FLT_TRUE_MIN` | `0.0` vs **`nan`** *(norm^2 underflow)* | `5.605e-45` vs **`0.0`** *(diff^2 underflow)* | `5.605e-45` vs `5.605e-45` |
| **Whole-Vector Collapse** `[1e-50,-1e-60,1e-200]` | `0.0` vs **`nan`** | `1.0` vs `1.0` | `1.0` vs `1.0` |
| **Max Finite `FLT_MAX`** `[FLT_MAX,0]` self | `0.0` vs **`nan`** *(norm^2 overflow)* | `0.0` vs `0.0` | `0.0` vs `0.0` |
| **Large Normal 128d** `[1e19]*128` vs `[-1e19]*128` | `2.0` vs **`nan`** | `2.263e20` vs **`inf`** | `2.56e21` vs `2.5599997e21` |
| **Large Normal 128d** `[1e20]*128` vs `[-1e20]*128` | `2.0` vs **`nan`** | `2.263e21` vs **`inf`** | `2.56e22` vs `2.5600005e22` |
| **Overflow Cast** `[1e39,0,0]` | finite vs **`DataError`** | finite vs **`DataError`** | finite vs **`DataError`** |
| **Near-Tie Sensitivity** `[1+1e-9,0]` vs `[1+3e-9,0]` | — | `cand_z` first (`1e-9 < 3e-9`) vs **`cand_a` first (`0.0 == 0.0` tie)** | — |
| Equal Distance Ties (CTE `ORDER BY ... COLLATE "C"`) | Exact ID match | Exact ID match | Exact ID match |

---

## 4. Finalized `Float32` Contract & Step 15.6.18.1 Kernel Findings

Following Step 15.6.18.1 source inspection (`pgvector v1.0.0`: `src/vector.h`, `src/vector.c`, `src/vecutils.c`) and empirical boundary tests ([validate_pgvector_numeric_contract.py](../scripts/validate_pgvector_numeric_contract.py)):

- **Exact C Kernel Accumulation:** `VectorL2SquaredDistance`, `VectorInnerProduct`, `VectorL1Distance`, and `VectorCosineSimilarity` accumulate sums in single-precision `float` (`float32`), while `VectorCosineSimilarity` promotes `norma` and `normb` to `double` before `sqrt((double) norma * (double) normb)` and clamps similarity to `[-1.0, 1.0]`.
- **Dimension-Aware Upper Bound (`M_D = 0.25 * sqrt(FLT_MAX / D)`):** Empirically verified finite across all 3 operators for `D in {1, 16, 128, 384, 768, 1536, 4096, 8192, 16000}` (`M_D = 4.612e18` at `D=1`, `3.646e16` at `D=16000`). Max dimension is pinned at `16,000` (`VECTOR_MAX_DIM`).
- **Cosine Lower Norm Guard (`max(|x_f32|) >= sqrt(FLT_MIN)` = `1.0842e-19`):** Prevents subnormal squared-norm collapse where `pgvector` divides a nonzero subnormal dot product by `norma = 0.0` (`+Inf` clamped to `1.0`, returning `0.0` for a 45-degree subnormal pair!) or yields `NaN` when orthogonal.
- **`strtof` Halfway Rounding Nuance:** Passing unrounded `float64` text `2.1019476964872256e-45` (`1.5 * FLT_TRUE_MIN`) directly to PostgreSQL `strtof` rounded down to `1.401e-45`, whereas NumPy `np.float32` rounded ties-to-even to `2.803e-45`. Application validation must quantize via `np.float32` prior to SQL serialization.
- **Consumer API Contract:** See [vector_float32_api_contract.md](vector_float32_api_contract.md) and updated [ADR-0001](adr/ADR-0001-postgresql-exact-vector-search-integration.md).
