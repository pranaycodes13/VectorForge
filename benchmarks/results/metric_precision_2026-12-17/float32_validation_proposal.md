# Proposed `Float32` Validation Contract for VectorForge (`pgvector` Integration Candidate)

**Date:** 2026-12-17  
**Milestone:** VectorForge Step 15.6.18  
**Evidence Sources:** [float32_boundary_results.json](float32_boundary_results.json), [metric_ranking_comparison.csv](metric_ranking_comparison.csv), and [float32_metric_compatibility.md](../../../docs/float32_metric_compatibility.md).  
**Status:** Design Proposal Only — Production validation ([vector.py](../../../backend/app/core/vector.py), [validation.py](../../../backend/app/indexing/validation.py), [distance.py](../../../backend/app/core/distance.py)) and public API remain unchanged.

---

## 1. Empirical Risks Requiring Guardrails

Testing against PostgreSQL `17.12` + `pgvector 1.0.0` established four concrete failure modes where valid `float64` VectorForge inputs fail, underflow, or return `NaN`/`Infinity` in `pgvector` without pre-validation:

1. **`float32` Overflow (`> FLT_MAX ≈ 3.4028235e38`):** `1e39` overflows `np.float32` to `inf` and causes PostgreSQL `CAST(:v AS vector)` to raise `DataError` (`SQLAlchemyError` → HTTP `500` if unvalidated!).
2. **Whole-Vector Underflow Collapse (`< ~0.5 * FLT_TRUE_MIN ≈ 7.006e-46`):** `[1e-50, -1e-60, 1e-200]` converts cleanly in `float64` (`Vector` succeeds), silently becomes `[0.0, 0.0, 0.0]` in `float32`, and returns **`NaN`** on cosine `<=>`.
3. **Unscaled Squared-Accumulator Instability in `pgvector` (`<=>` & `<->`):** Unlike VectorForge's `max_abs` scaling in `cosine_distance(s)`, `pgvector 1.0.0` computes `sum(x^2)` and `sum((x-y)^2)` directly in `float32`:
   - **Subnormal square underflow:** `[4 * FLT_TRUE_MIN, 0, 0]` vs `[8 * FLT_TRUE_MIN, 0, 0]` returns `euclidean = 0.0` and `cosine = NaN` in `pgvector` (while `manhattan = 5.605e-45`).
   - **Large-normal square overflow:** `[1e19]*128` vs `[-1e19]*128` overflows intermediate `norm^2` (`128e38 > FLT_MAX`), returning **`cosine = NaN`** and **`euclidean = Infinity`** (while `[1e20]*128` `<+>` Manhattan remains finite `2.56e22` until `sum(|x-y|) > FLT_MAX`).
4. **Zero Vectors in Cosine `<=>`:** Both zero queries and zero stored candidates return `NaN` in `<=>`.

---

## 2. Classification of Proposed Rules

### Category A — Universal Safety Requirements (Mandatory Before Any Cutover)

| Rule ID | Applies To | Rule Specification | HTTP Mapping |
|---|---|---|---|
| **SAFE-1** | Insert + Query | Reject non-finite (`NaN`, `+Inf`, `-Inf`), non-numeric, boolean, empty, or dimension-mismatched inputs (existing behavior). | `422 Unprocessable Content` |
| **SAFE-2** | Insert + Query | Enforce `pgvector` scalar representability bounds: reject any component exceeding IEEE-754 `float32` finite limits (`np.isfinite(np.float32(x)) == False`) before SQL casting so PostgreSQL `DataError` (`500`) never leaks. | `422 Unprocessable Content` |
| **SAFE-3** | Insert + Query | **Whole-Vector Underflow Guard:** If a non-zero `float64` input (`max(abs(x)) > 0`) collapses to all-zero `float32` (`max(abs(np.float32(x))) == 0`), reject explicitly instead of silently persisting or querying `[0, ..., 0]`. | `422 Unprocessable Content` |
| **SAFE-4** | Cosine Query + Stored Candidate | Zero vectors (exact zero on insert OR sub-`~1e-19` norm^2 collapse where `pgvector` `<=>` yields `NaN`) must never return `NaN` distances. Either block zero-norm vectors when `<=>` is queried inside the `REPEATABLE READ` snapshot (matching `VectorSearchService`'s `422`), or enforce post-query/trigger finiteness assertions before serialization. | `422 Unprocessable Content` (`VectorValidationError`) |
| **SAFE-5** | Euclidean & Manhattan | Never auto-normalize stored vectors on write (alters L2/L1 geometry). Validate returned PostgreSQL distances with `math.isfinite(distance)` or restrict component magnitudes below squared-sum / difference overflow bounds; reject non-finite overflow with explicit `VectorValidationError` instead of invalid JSON `Infinity`. | `422 Unprocessable Content` |

### Category B — Explicit Product / API Contract Approvals Required

1. **Precision Disclosure (`float64` Input → `float32` Persistence):** Decide whether `POST /vectors` and `GET /vectors/{id}` explicitly accept `float64` JSON numbers and document `float32` quantization (`~7` decimal digits; `~1e-8` cosine / `~1e-7` L2 / `~2e-7` L1 relative deltas in normal distributions), accepting that `GET /vectors/{id}` returns the persisted `float32`-quantized floats.
2. **Individual Component Subnormal / Partial Underflow Policy:** Decide between:
   - *Policy Option 1 (Permissive Component Underflow — Recommended for ML Embeddings):* Allow valid `float32` subnormals and partial tiny components (e.g., `[1.0, 1e-60]`) as long as the whole vector does not collapse and cosine norm^2 stays above `float32` underflow (`>= ~1e-18` per vector L2 norm), OR
   - *Policy Option 2 (Strict Component Normal Range):* Reject any nonzero component outside `[FLT_MIN_NORMAL, sqrt(FLT_MAX / D)]` (`[1.175e-38, ...]`) — blocks scientific vectors spanning wide scale exponents (`422`), eliminating silent precision drops.
3. **Near-Tie Ranking Sensitivity:** Accept that coordinates differing by `< ~1.2e-7` relative (float32 ULP, e.g. `1.0 + 1e-9` vs `1.0 + 3e-9`) can tie in `float32` and resolve deterministically by `(distance, vector_id COLLATE "C")`, whereas `float64` distinguishes them.
4. **Vector-Norm Safe Working Envelope (`~1e-18` to `~1e18`):** Decide whether to enforce a uniform strict component envelope at write time (e.g., `|x_i| <= 1e18` and vector norm `>= 1e-15` if non-zero) so **all three metrics (`cosine`, `euclidean`, `manhattan`) remain guaranteed finite inside `pgvector`**, or reject only when a specific metric overflows/underflows at query time.

---

## 3. Recommended Policy Combination

For VectorForge Option A conditional acceptance:
- Enforce **SAFE-1..SAFE-5** universally at schema/domain validation boundaries.
- Adopt **Permissive Subnormal / Partial Underflow + Safe Squared-Norm Envelope** at write time if zero-vector L2/L1 storage is still required, while keeping zero-vector `cosine` rejection (`422`) consistent with existing `VectorSearchService` behavior — OR tighten zero-vector rejection at collection/vector write time if L2/L1 collections do not require storing all-zero vectors.
