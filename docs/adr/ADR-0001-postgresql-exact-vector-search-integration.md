# ADR-0001: PostgreSQL-Side Exact Vector Search Integration via `pgvector`

**Status:** **ACCEPTED CONDITIONALLY** (Numeric Contract Finalized in Step 15.6.18.1 — Pending Infrastructure, Recovery, Transaction, Metadata & End-to-End API Gates)  
**Date:** 2026-12-17 (Updated 2026-12-18 for Step 15.6.18.1)  
**Milestones:** VectorForge Step 15.6.17, 15.6.18, 15.6.18.1  
**Scope:** Architecture & numeric contract finalization only. Zero changes to application code, Alembic migrations, Dockerfiles, Compose manifests, PostgreSQL images, or live data.

---

## 1. Context & Problem Statement

VectorForge currently persists vectors as PostgreSQL `double precision[]` arrays (`ARRAY(DOUBLE_PRECISION)`) on the `vectors` table inside `postgres:17-alpine` (PostgreSQL `17.12`, where `pgvector` is not installed). During `POST /collections/{collection_name}/search`, [VectorSearchService.search](../../backend/app/services/search_service.py#L151-L312) streams bounded keyset-paginated batches (`batch_size = 1000` default, max `5000`) through [VectorRepository.iter_vector_batches](../../backend/app/storage/repository.py#L381-L465) inside a `REPEATABLE READ` transaction, computes NumPy `float64` distances in Python ([distance.py](../../backend/app/core/distance.py)), maintains a bounded max-heap of size `k`, and hydrates metadata only for winning IDs.

Although Step 15.6.15 vectorization accelerated Python scoring (`613` tests passing, Alembic head `04e499ce2ac0`), full-collection transfer of `double precision[]` arrays over TCP/Psycopg still constrains throughput at 1k–10k scale. In Step 15.6.16B, an isolated PostgreSQL `17.12` + `pgvector 1.0.0` benchmark achieved `5.415–13.648 ms` p50 exact cosine latency versus `183.573–1,962.557 ms` for `VectorSearchService` (**32.7× to 219.2× speedup**).

VectorForge must decide whether and how to integrate PostgreSQL-side `pgvector` exact search without sacrificing tenant isolation, transaction consistency, metadata hydration, disaster recovery, or well-defined numerical semantics across all public distance metrics (`cosine`, `euclidean`, `manhattan`).

---

## 2. Evidence Classification

This ADR explicitly distinguishes between directly observed facts and assumptions:

- **Source-Code Observations (Verified in `backend/`):**
  - **Models ([models.py](../../backend/app/database/models.py)):** `tenants`, `api_keys` (FK `tenants.id` `CASCADE`), `collections` (FK `tenants.id` `RESTRICT`, unique `(tenant_id, name)`, `dimension > 0` with no upper limit), and `vectors` (`id` UUID PK, `collection_id` UUID FK `CASCADE`, `vector_id` `Text` unique per collection, `values` `ARRAY(DOUBLE_PRECISION)`, `metadata` `JSONB`).
  - **Metrics & Validation ([distance.py](../../backend/app/core/distance.py), [search.py](../../backend/app/api/schemas/search.py), [vector.py](../../backend/app/core/vector.py)):** Public search exposes `Literal["cosine", "euclidean", "manhattan"]`. All calculations run in `float64`. Vectors are **never normalized on storage**. `Vector.__post_init__` permits all-zero vectors at insertion; only `cosine` search (`validate_query(..., metric="cosine")` and `cosine_distances`) rejects zero vectors (`VectorValidationError` → HTTP `422`), whereas `euclidean` and `manhattan` allow zero vectors.
  - **Session Lifecycle ([dependencies.py](../../backend/app/api/dependencies.py), [session.py](../../backend/app/database/session.py)):** Bearer API key auth executes in a short-lived closed `Session`, followed by Redis rate limiting (`RateLimitedTenantDep`), then `VectorSearchService.search` opens a separate `REPEATABLE READ` transaction spanning ownership check, vector scoring, and `get_vectors_by_ids` metadata hydration.
  - **Infrastructure & Recovery ([docker-compose.yml](../../docker-compose.yml), [backup_postgres.py](../../backend/scripts/backup_postgres.py), [verify_postgres_backup.py](../../backend/scripts/verify_postgres_backup.py)):** Primary PostgreSQL runs `postgres:17-alpine` (no `pgvector`). Backups use `pg_dump --format=custom` with SHA-256 manifests and isolated `pg_restore --single-transaction` verification.
- **Measured Benchmark & Catalog Evidence (Step 15.6.15, 15.6.16B & Read-Only PG 17.12 / pgvector 1.0.0 Catalog Inspection):**
  - `pgvector 1.0.0` exposes `<=>` (cosine), `<->` (L2), `<+>` (L1) on `vector` returning `double precision`, plus `btree`, `hnsw` (`vector_{cosine,ip,l1,l2}_ops`), and `ivfflat` (`vector_{cosine,ip,l2}_ops` — no L1 opclass on IVFFlat).
  - Exact tagged `pgvector v1.0.0` C source ([`src/vector.h`](https://github.com/pgvector/pgvector/blob/v1.0.0/src/vector.h), [`src/vector.c`](https://github.com/pgvector/pgvector/blob/v1.0.0/src/vector.c), [`src/vecutils.c`](https://github.com/pgvector/pgvector/blob/v1.0.0/src/vecutils.c)) confirms `VECTOR_MAX_DIM = 16000`, text parsing via `strtof` + `CheckElement`, and single-precision `float` accumulators inside `VectorL2SquaredDistance`, `VectorInnerProduct`, `VectorL1Distance`, and `VectorCosineSimilarity` (promoting `norma` and `normb` to `double` before `sqrt((double) norma * (double) normb)`, then clamping `similarity` to `[-1.0, 1.0]` in `cosine_distance`).
  - Untyped `vector` (without `(D)`) works cleanly in exact `<=>`/`<->`/`<+>` queries and supports up to `16,000` dimensions (`16,001` rejected with `ProgramLimitExceeded` / `OperationalError`).
  - Step 15.6.16B measured `32.7×–219.2×` p50 cosine speedups on simplified schema tables (`vectors_{16,128,384,768}`), and Step 15.6.18 confirmed `Recall@10/50 = 1.0` and `0` rank flips across all 240 `(dataset, metric, query)` evaluations (`cosine`, `euclidean`, `manhattan`) and `bench_tie_fixture`.
  - Step 15.6.18 & 15.6.18.1 boundary tests proved:
    - Dimension-aware upper bound $M_D = 0.25 \sqrt{\text{FLT\_MAX} / D}$ kept all three operators finite across all tested dimensions (`1, 16, 128, 384, 768, 1536, 4096, 8192, 16000`) under worst-case opposite-sign and orthogonal fixtures.
    - Below $\sqrt{\text{FLT\_MIN}}$ (`~1.0842e-19`), subnormal cosine pairs such as `[FLT_TRUE_MIN, FLT_TRUE_MIN, 0]` vs `[1, 0, 0]` trigger `norma = 0.0` division (`+Inf` clamped to `1.0` → bogus `cosine_distance = 0.0` instead of `~0.2929`) or `NaN` when orthogonal.
    - PostgreSQL `strtof` rounded `"2.1019476964872256e-45"` (`1.5 * FLT_TRUE_MIN`) down to `1.401e-45` whereas NumPy `np.float32` rounded ties-to-even to `2.803e-45`, proving the API must serialize already-quantized `float32` scalars (or binary `float4`).
- **Remaining Unmeasured Areas (Explicit Unknowns):**
  - End-to-end production API latency with full HTTP auth, Redis rate limiting, `REPEATABLE READ`, `collections` join/filter, and `JSONB` metadata hydration has **not** yet been measured under `pgvector`.
  - Operational backup/restore, Alpine→Debian collation migration, and staged Alembic cutover drills have **not** yet been executed.

---

## 3. Architecture Options Considered

Detailed technical analysis appears in [pgvector_integration_design.md](../pgvector_integration_design.md). Summary:

1. **Option A — `pgvector` as Canonical Vector Storage:** Replace `vectors.values double precision[]` with untyped `pgvector` `vector` in the single PostgreSQL database; compute exact `<=>` / `<->` / `<+>` Top-K inside PostgreSQL; hydrate `metadata` JSONB within the same `REPEATABLE READ` snapshot.
2. **Option B — Canonical `double precision[]` + Companion `vector` Column:** Keep `values double precision[]` authoritative and add a synchronized `pgvector` companion column in `vectors` for search. Eliminates `GET /vectors/{id}` precision loss, *but* doubles vector storage/WAL, adds backfill/write-sync complexity, and **cannot guarantee exact `float64` Top-K ordering** via shortlist reranking (near-tie candidates ranked `K+1..N` in `float32` can legitimately outrank `#K` in `float64`).
3. **Option C — Separate `pgvector` Search Database:** Keep existing PostgreSQL unchanged and replicate vectors to a second PostgreSQL+pgvector instance. Introduces distributed write inconsistency, outbox/CDC failure modes, snapshot skew between search results and metadata/tenant revocation, and split backup/DR recovery.
4. **Option D — Retain Current `double precision[]` + NumPy `float64` Vectorized Search:** Zero migration/precision risk and already operational, *but* retains TCP row-deserialization bottleneck (`1.7–2.0 s` p50 at `10k×128` and `2k×768`, `<1.5 QPS` at `C=2`) and has no native database ANN upgrade path.

---

## 4. Weighted Decision Matrix

Criteria weighted as specified in Step 15.6.17 (1 = poorest, 5 = strongest):

| Criterion | Weight | Option A (Canonical pgvector) | Option B (Dual Column) | Option C (Separate Search DB) | Option D (Retain float64 NumPy) |
|---|---:|---:|---:|---:|---:|
| Correctness & precision | 20% | 3 *(0.60)* | 3 *(0.60)* | 2 *(0.40)* | 5 *(1.00)* |
| Write consistency | 15% | 5 *(0.75)* | 4 *(0.60)* | 1 *(0.15)* | 5 *(0.75)* |
| Search latency | 15% | 5 *(0.75)* | 4 *(0.60)* | 3 *(0.45)* | 1 *(0.15)* |
| Tenant isolation & security | 15% | 5 *(0.75)* | 5 *(0.75)* | 3 *(0.45)* | 5 *(0.75)* |
| Migration & rollback safety | 15% | 2 *(0.30)* | 3 *(0.45)* | 3 *(0.45)* | 5 *(0.75)* |
| Operational simplicity | 10% | 4 *(0.40)* | 3 *(0.30)* | 1 *(0.10)* | 5 *(0.50)* |
| Storage & memory efficiency | 5% | 5 *(0.25)* | 2 *(0.10)* | 1 *(0.05)* | 3 *(0.15)* |
| Future ANN extensibility | 5% | 5 *(0.25)* | 4 *(0.20)* | 4 *(0.20)* | 1 *(0.05)* |
| **Weighted Total** | **100%** | **4.05 / 5.00** | **3.60 / 5.00** | **2.25 / 5.00** | **4.10 / 5.00** |

### Why Option A Is Selected Conditionally Over Raw Score Leader Option D
Option D edges out Option A in raw weighted points (`4.10` vs `4.05`) purely because staying on existing code avoids all migration, PostgreSQL base-image change, and `float32` precision risk. However, **Option D scores `1/5` on search latency and `1/5` on ANN extensibility**, already consuming `1.7–2.0 s` p50 for only `2k–10k` vectors (`<1.5 QPS` under 2-worker concurrency). Rather than letting the static 0.05-point margin lock VectorForge into TCP array streaming, this ADR **overrides the raw point tie in favor of Option A conditionally** — *only if* stakeholders accept an explicit `float32` contract and all six hard gates in Section 6 pass. If `float64` full-range precision on `GET`/`L2`/`L1` is deemed mandatory by product requirements, Option D becomes the binding choice without dual-write compromises.

---

## 5. Decision & Rationale

**Decision: ACCEPTED CONDITIONALLY — Option A (`pgvector` as canonical `vector` storage in the primary PostgreSQL 17 cluster, exact unindexed search first, with finalized IEEE-754 `float32` contract from Step 15.6.18.1).**

### Finalized `Float32` Product Contract Decisions (Step 15.6.18.1)
Full external contract specification appears in [vector_float32_api_contract.md](../vector_float32_api_contract.md):
- **Canonical Precision (Decision A):** `pgvector` IEEE-754 single-precision `vector` (`float32`) is canonical persisted storage. `POST` accepts JSON numeric inputs, rounds to `float32`, and `GET` returns persisted `float32` values (no bitwise `float64` preservation).
- **Ranking Behavior (Decision B):** Exact search ranks by PostgreSQL `pgvector` distance calculations (`<=>` cosine, `<->` euclidean, `<+>` manhattan) ordered by `(distance ASC, vector_id COLLATE "C" ASC)` with no `float64` reranking; near-tie rankings can differ from historical `float64` ordering and the contract makes no claim of `float64` equivalence.
- **No Normalization (Decision C):** Stored and query vectors are never automatically normalized, preserving raw magnitudes for `euclidean` and `manhattan`.
- **Numeric Envelope & Validation Guards (Decision D, HTTP `422`):**
  - **Max Dimension:** `16000` (matching `pgvector 1.0.0` `VECTOR_MAX_DIM`).
  - **Strict Component Underflow Policy:** Exact `0.0` / `-0.0` stay zero; nonzero inputs converting to nonzero normal or subnormal `float32` are accepted (subject to cosine lower guard), while **any nonzero input component rounding to `float32` zero (`< 0.5 * FLT_TRUE_MIN ≈ 7.006e-46`) or overflowing to `Infinity` is rejected with HTTP `422`**. Inputs are quantized via `np.float32` before SQL serialization to prevent `strtof` halfway decimal drift.
  - **Dimension-Aware Upper Bound:** Both stored and query vectors satisfy $\max_i |x_i| \le M_D = 0.25 \sqrt{\text{FLT\_MAX} / D}$ (enforced as largest `float32 <= M_D`, spanning `4.612e18` at $D=1$ down to `3.646e16` at $D=16000$).
  - **Cosine Lower Norm Guard:** Nonzero vectors satisfy $\max_i |x_i| \ge \sqrt{\text{FLT\_MIN}} \approx 1.0842 \times 10^{-19}$ so squared norms stay positive normal `float32`.
  - **Zero-Vector Semantics & Same-Snapshot Guard:** Zero vectors remain storable and searchable via `euclidean` and `manhattan`; cosine queries reject zero query vectors and collections containing any zero-vector candidate using a same-snapshot check (e.g., `EXISTS (SELECT 1 FROM vectors WHERE collection_id = :cid AND vector_norm(embedding) = 0)` inside the `REPEATABLE READ` transaction) → HTTP `422`.
  - **Result Finiteness Check:** Application asserts `math.isfinite(distance)` across all returned rows; any non-finite distance fails the search transaction cleanly with HTTP `422` (never filtered, clamped, or returned partially).

### Rationale
- **Single Source of Truth:** Preserves transactional ACID writes (`add_vector`, `add_vectors`, `delete_vector`, `delete_collection`), existing tenant/API-key tables, and single-snapshot `REPEATABLE READ` visibility for both scoring and `metadata` hydration.
- **Step-Change Exact-Search Headroom:** Eliminates fetching thousands of multi-hundred-dimensional `float64[]` rows into Python per search while keeping exact brute-force semantics (`100%` of collection rows evaluated, no ANN approximation) at `~5–15 ms` query engine cost.
- **Flexible Variable Dimensions Without Multi-Table Sharding:** Using untyped `vector` on `vectors` preserves the single-table relational schema across variable per-collection dimensions up to `16,000` (while keeping `collections.dimension` + DB check constraint enforcement).
- **Avoids Half-Measures:** Rejects Option B (avoids doubling storage/WAL and false claims of float64-exact Top-K via shortlist reranking) and Option C (avoids distributed transactional hazards and split DR backups).

### Rejected Alternatives
- **Option B (`double precision[]` + `vector` companion):** Rejected because dual columns waste ~1.5× vector storage/WAL, require complex backfill/sync, and still cannot guarantee exact `float64` Top-K unless scanning all `float64` rows anyway. Option B is **acceptable only as a temporary migration column** inside Phase 2–5 cutover before dropping the legacy array, never as a permanent steady-state design.
- **Option C (Separate search DB):** Rejected due to distributed consistency, outbox lag, metadata skew, and dual-cluster backup/restore operational overhead.
- **Option D (Retain current NumPy `float64`):** Not chosen as the growth target due to `O(N × D)` network deserialization bottleneck, but explicitly preserved as the **authoritative fallback** if Option A's pre-implementation gates fail.

---

## 6. Hard Requirements Before Implementation Starts

Implementation **must not begin** until all six gates are explicitly satisfied:

1. **Product Sign-Off on `Float32` Application Contract — COMPLETED (Step 15.6.18.1):** IEEE-754 `float32` precision, non-equivalence to `float64` on near-ties, strict component underflow, $M_D$ upper bound, $\sqrt{\text{FLT\_MIN}}$ lower guard, `16000` max dimension, and HTTP `422` contract recorded in [vector_float32_api_contract.md](../vector_float32_api_contract.md).
2. **Euclidean (`<->`) & Manhattan (`<+>`) Empirical Parity Validation — COMPLETED (Step 15.6.18 & 15.6.18.1):** `Recall = 1.0`, `0` rank inversions across normal benchmark sets (`A1`–`B3`), and empirical boundary verification of `<=>`, `<->`, `<+>` across `D = 1..16000` completed (`16/16` contract tests + `24/24` metric parity tests passing).
3. **PostgreSQL Container & Backup/Restore Compatibility Rehearsal (OPEN — Step 15.6.19):** Select/pin immutable `pgvector`-capable PostgreSQL 17 image (`pgvector/pgvector:1.0.0-pg17`), address Alpine `musl` → Debian `glibc` volume migration and `COLLATE "C"` consistency, and rehearse `pg_dump` + `verify_postgres_backup.py --restore` with `CREATE EXTENSION vector`.
4. **Same-Snapshot Zero-Candidate & Metadata Hydration Implementation Design Validation (OPEN — Step 15.6.19/20):** Implement & verify the `REPEATABLE READ` zero-candidate cosine check, `isFinite` distance guard, and `WITH topk` winner-only `JSONB` hydration path.
5. **End-to-End Full-API Prototype Benchmark Gate (OPEN — Step 15.6.20/21):** Measure full HTTP + Auth + Redis rate limiting + `REPEATABLE READ` + `JSONB` hydration latency on `127.0.0.1:8015` vs Step 15.6.13/15.6.15 baselines.
6. **Reversible Pre-Cutover `Float64` Snapshot Retention (OPEN — Step 15.6.20):** Retain verified pre-cutover `pg_dump --format=custom` archive (plus SHA-256 manifest) of the original `float64` database until soak acceptance closes.

---

## 7. Consequences

- **Performance & Memory:** Expected dramatic reduction in search latency and Python process RSS (`90–147 MiB` observed in isolated client vs `168–232 MiB`), at the cost of increased PostgreSQL shared-buffer working-set residency and TOAST reads for dimensions `>= ~500` (`vectors_768`).
- **Numerical Semantics:** Slight quantization differences (`~1e-8` cosine delta observed) and narrower dynamic range (`float32` vs `float64`).
- **Operations & Upgrades:** Primary Docker PostgreSQL service must transition from `postgres:17-alpine` to a pinned `pgvector`-enabled PostgreSQL 17 image; all dev/staging/CI/DR target environments must carry identical `pgvector` server binaries.
- **API Backward Compatibility:** `VectorSearchRequest.batch_size` remains accepted for API schema stability (either unused/deprecated gracefully or reserved for fallback/streaming mode).

---

## 8. Phased Implementation Roadmap & Step 15.6.20 Gate Status

1. **Step 15.6.18 & 15.6.18.1 — Metric Parity & Float32 Contract Sign-off (DONE):** Verified `<->` and `<+>` exact parity, verified `M_D` and `sqrt(FLT_MIN)` bounds against `pgvector 1.0.0`, and finalized [vector_float32_api_contract.md](../vector_float32_api_contract.md).
2. **Step 15.6.19 — PostgreSQL 17 + `pgvector` Image & DR Validation (DONE):** Pinned `pgvector/pgvector:1.0.0-pg17` (`sha256:5b07d56d9dff59b4dcfa6bb385f1870c9c4a2f30389bab4444e8d361e0739061`), verified Alpine→Debian `COLLATE "C"` parity, and rehearsed `backup_postgres.py` + `verify_postgres_backup.py --restore`.
3. **Step 15.6.20 — Application Integration, Migration & End-to-End Verification (DONE IN ISOLATED DR CLUSTER):** Implemented `float32` numeric contract, Alembic revision `7f3c2a9b41e0`, `COLLATE "C"` indexing, and `pgvector` exact search; validated `635/635` pytest tests, `ruff check`, `22,008`-vector 3-metric oracle parity, post-migration backup/restore (`rc=0`), and `127.0.0.1:8015` full-API benchmarks (`32.3–50.5 ms` p50). See [pgvector_application_integration.md](../pgvector_application_integration.md). *(Primary `vectorforge-postgres` and `vectorforge-api-local-staging` remain untouched until explicit cutover.)*
4. **Future (Unscheduled) — Primary Cluster Cutover & Selective ANN (`HNSW`) Evaluation:** Execute controlled cutover from `postgres:17-alpine` to `pgvector/pgvector:1.0.0-pg17` when authorized; only if collection sizes outgrow exact scans, evaluate partial/collection-scoped HNSW indexes with recall SLAs.
