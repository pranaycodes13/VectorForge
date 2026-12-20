# VectorForge `Float32` Vector Storage & Search API Contract

**Status:** Finalized Contract Specification (Step 15.6.18.1 — Design Baseline for Option A Integration; Public API Code Untouched Until Migration)  
**Target Storage Engine:** PostgreSQL `17.12` + `pgvector 1.0.0` (`vector` type)  
**Supersedes (Upon Cutover):** Legacy IEEE-754 `float64` (`double precision[]`) storage and scoring behavior

> **Scope Note:** This specification distinguishes **contractual guarantees** enforced by the future `pgvector`-backed VectorForge API from **measured implementation behavior** observed against `pgvector v1.0.0` (`pgvector/pgvector:1.0.0-pg17`).

---

## 1. Storage Precision

- **Contractual Guarantee:** Persisted vector coordinates use IEEE-754 binary32 (**`float32`**, ~7 significant decimal digits) via PostgreSQL `pgvector` `vector`.
- Inputs supplied as JSON numbers are parsed as `float64` and **rounded to the nearest representable `float32`** (ties-to-even) prior to database persistence.
- Bitwise preservation of higher-precision `float64` inputs is **not guaranteed**.

---

## 2. Numeric Range & Dimension-Aware Upper Bound

All stored vectors and query vectors must use finite IEEE-754 `float32` coordinates within a conservative **dimension-aware upper bound** designed around `pgvector v1.0.0`'s `float32` loop accumulators (`VectorL2SquaredDistance`, `VectorCosineSimilarity`, `VectorL1Distance` in `src/vecutils.c`):

$$M_D = 0.25 \times \sqrt{\frac{\text{FLT\_MAX}}{D}}$$

where $\text{FLT\_MAX} \approx 3.4028235 \times 10^{38}$ and $D$ is the collection dimension.

Every vector component $x_i$ (after conversion to `float32`) must satisfy $|x_i| \le M_D$:

| Dimension $D$ | Upper Bound $M_D$ (safe `float32`) | Worst-Case $L_2^2$ Sum | Max $L_1$ Opposite Sum |
|---:|---:|---:|---:|
| `1` | `4.6116857e+18` | `8.507e+37` | `9.223e+18` |
| `16` | `1.1529214e+18` | `8.507e+37` | `3.689e+19` |
| `128` | `4.0761927e+17` | `8.507e+37` | `1.044e+20` |
| `384` | `2.3533911e+17` | `8.507e+37` | `1.807e+20` |
| `768` | `1.6640987e+17` | `8.507e+37` | `2.556e+20` |
| `1536` | `1.1766955e+17` | `8.507e+37` | `3.615e+20` |
| `4096` | `7.2057590e+16` | `8.507e+37` | `5.903e+20` |
| `8192` | `5.0952408e+16` | `8.507e+37` | `8.348e+20` |
| `16000` | `3.6458577e+16` | `8.507e+37` | `1.167e+21` |

*Cosine Lower Bound (Nonzero Vectors):* To prevent intermediate `norma` underflow in `VectorCosineSimilarity` (measured to clamp `+Inf` to `1.0` or emit `NaN` on subnormal inputs), any nonzero stored or query vector subject to cosine search must satisfy:

$$\max_i |x_i^{(\text{f32})}| \ge \sqrt{\text{FLT\_MIN}} \approx 1.0842022 \times 10^{-19}$$

where $\text{FLT\_MIN} \approx 1.1754944 \times 10^{-38}$ is the smallest positive normal `float32`.

---

## 3. Dimension Restrictions

- **Supported Collection Dimensions:** Integer $D$ with $1 \le D \le 16000$ (`VECTOR_MAX_DIM = 16000` in `pgvector v1.0.0` `src/vector.h`).
- Every inserted vector and search query vector must match the target collection's configured `dimension` exactly.
- Requests specifying $D \le 0$ or $D > 16000$ are rejected with HTTP `422 Unprocessable Content`.

---

## 4. Input Validation (`POST /vectors`, `POST /vectors/batch`, `POST /search`)

All requests undergo strict validation **before** database SQL serialization:
1. Numeric finite check (`NaN`, `+Inf`, `-Inf`, booleans, strings, empty vectors rejected).
2. Dimension match (`len(values) == collection.dimension` and `1 <= dimension <= 16000`).
3. `float32` conversion check (no overflow to `Infinity`).
4. Strict component underflow check (Section 5).
5. Dimension-aware upper bound check (`max(abs(f32)) <= M_D`).
6. Nonzero cosine lower norm check (`max(abs(f32)) >= sqrt(FLT_MIN)`).
7. Query vectors are converted via `np.float32` in Python prior to parameter binding so PostgreSQL `strtof` cannot diverge on decimal halfway edge cases.

---

## 5. Subnormal Policy

- `float32` positive subnormal values span from `FLT_TRUE_MIN ≈ 1.4012985e-45` up to `FLT_MIN ≈ 1.1754944e-38` (and negative equivalents).
- Nonzero subnormal components **are accepted as individual coordinates** when the full vector satisfies the collection's cosine lower norm guard (for example, `[1.0, 1e-42, 0.0]` is valid).
- All-subnormal nonzero vectors (e.g., `[1e-42, 1e-42]`) fail the cosine lower norm guard $\max_i |x_i| \ge 1.0842 \times 10^{-19}$ and are rejected (`422`).

---

## 6. Underflow & Overflow Rules (Strict Component Policy)

- **Exact Zero:** Submitted `0.0` and `-0.0` remain zero cleanly.
- **Strict Component Underflow:** Any **nonzero** input coordinate (`x != 0.0`) whose `float32` representation rounds to `0.0` (e.g., `|x| <= 0.5 * FLT_TRUE_MIN ≈ 7.0064923e-46`, including historical `1e-200` values) is **rejected with HTTP `422`** to prevent silent deletion of nonzero coordinates.
- **Overflow:** Any coordinate overflowing `float32` (`> FLT_MAX` or `> M_D`) is **rejected with HTTP `422`**.
- Normal rounding slightly alters decimal coordinates (e.g. `0.1` persists as `0.10000000149011612`), which is permitted by contract.

---

## 7. Zero-Vector Semantics

| Operation | Exact Zero Vector Behavior |
|---|---|
| `POST /vectors` / `/batch` | **Permitted** (`0.0` components store cleanly). |
| `POST /search` (`metric = "euclidean"`) | **Permitted** for both zero query vectors and zero candidate vectors (`distance = ||v||_2`). |
| `POST /search` (`metric = "manhattan"`) | **Permitted** for both zero query vectors and zero candidate vectors (`distance = ||v||_1`). |
| `POST /search` (`metric = "cosine"`) | **Rejected (`422`)** if the query vector is zero **OR** if the target collection contains any zero-vector candidate (enforced via same-snapshot `REPEATABLE READ` check; pgvector `NaN` is never returned). |

---

## 8. Metric Behavior & No Normalization

| API `metric` | Exact PostgreSQL `pgvector` Operator | Formula Over Stored `float32` Vectors | Auto-Normalization? |
|---|---|---|---|
| `"cosine"` | `<=>` | $1.0 - \frac{a \cdot b}{\|a\|_2 \|b\|_2}$ | **No** (stored/query magnitudes untouched) |
| `"euclidean"` | `<->` | $\sqrt{\sum_i (a_i - b_i)^2}$ | **No** (raw magnitudes preserved) |
| `"manhattan"` | `<+>` | $\sum_i |a_i - b_i|$ | **No** (raw magnitudes preserved) |

- Search is **strictly exact** (100% of vectors in the authorized collection evaluated; no HNSW, IVFFlat, binary quantization, or `halfvec`/`float16`).
- Post-query finiteness assertion guarantees `NaN` or `Infinity` distances abort cleanly (`422`) and never produce partial or clamped responses.

---

## 9. `GET` Precision Contract

- `GET /collections/{collection_name}/vectors/{vector_id}` returns the **persisted `float32` values** serialized as standard JSON numbers.
- Clients retrieving a previously inserted `float64` vector will receive the rounded IEEE-754 `float32` values rather than the original `float64` payload. Metadata and tenant isolation remain unchanged.

---

## 10. Search Ranking & Near-Tie Semantics

- Results are ordered deterministically by `(distance ASC, vector_id COLLATE "C" ASC)`.
- Distances and rankings are computed directly over persisted `float32` vectors without `float64` reranking.
- Two distinct `float64` vectors whose separation falls below `float32` precision (`~1.2e-7` relative ULP, or squared difference underflow) can collapse to equal `float32` distance (including `0.0` under Euclidean/Manhattan) and resolve ties deterministically by `vector_id` code-point order. Historical `float64` tie/near-tie ordering is **not guaranteed**.

---

## 11. Error Response Examples (`HTTP 422 Unprocessable Content`)

Out-of-contract vector inputs or numerical validation failures return standard JSON `422` error responses (no PostgreSQL `500 DataError` leakage):

```json
{
  "detail": "Vector component exceeds safe float32 bound for dimension 128 (max allowed: 4.076192657058038e+17)"
}
```

```json
{
  "detail": "Nonzero vector component underflows to zero in float32"
}
```

```json
{
  "detail": "Cosine distance is undefined for zero vectors"
}
```

---

## 12. Versioning & Migration Implications

1. Existing callers relying on `1e-200`..`1e200` exponents must adjust magnitudes into the supported `float32` safety envelope (`[1.084e-19, M_D]`) prior to cutover.
2. Integration tests comparing `GET /vectors/{id}` values or exact distance digits must expect `float32` (~`1e-7`–`1e-6` tolerance) rather than `float64` (`1e-12`).
3. Near-tie query assertions must allow `float32` tie resolution rather than expecting `float64` micro-deltas.
4. Tenant isolation (`404` cross-tenant boundary), API-key auth, rate limiting, `REPEATABLE READ` snapshot visibility, and JSON metadata hydration semantics remain invariant.

---

## 13. Examples: Safe vs. Rejected Inputs (`D = 128`)

| Example Vector (`D = 128`) | Contract Decision | Reason |
|---|---|---|
| `[0.123456789, -0.5, ..., 0.25]` | **ACCEPTED** | Normal `float32` range; persisted rounded (`0.123456791`, etc.). |
| `[1.0, 1e-42, 0.0, ..., 0.0]` | **ACCEPTED** | `1e-42` is nonzero `float32` subnormal; `max(|x|) = 1.0 >= sqrt(FLT_MIN)`. |
| `[0.0, 0.0, ..., 0.0]` | **ACCEPTED (Insert, L2, L1)** / **REJECTED (Cosine Search `422`)** | Exact zero vectors allowed except under cosine metric. |
| `[1e-50, 0.0, ..., 0.0]` | **REJECTED (`422`)** | Nonzero `1e-50` underflows to `float32` `0.0` (strict underflow rule). |
| `[1e-25, 0.0, ..., 0.0]` | **REJECTED (`422`)** | Fails nonzero cosine lower norm guard (`1e-25 < 1.0842e-19`). |
| `[5e17, 0.0, ..., 0.0]` | **REJECTED (`422`)** | Exceeds $M_{128} \approx 4.076 \times 10^{17}$. |
| `[NaN, 1.0, ..., 0.0]` or `[1e39, ...]` | **REJECTED (`422`)** | Non-finite / `float32` overflow. |
