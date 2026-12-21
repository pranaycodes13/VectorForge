# VectorForge

**Correctness-First Multi-Tenant Vector Retrieval Engine**

A PostgreSQL + `pgvector` powered API for exact, deterministic vector similarity search with strict tenant isolation.

[![CI](https://github.com/pranaycodes13/VectorForge/actions/workflows/ci.yml/badge.svg)](https://github.com/pranaycodes13/VectorForge/actions/runs/50792400681)
![Python 3.13](https://img.shields.io/badge/Python-3.13-3776AB?logo=python&logoColor=white)
![PostgreSQL 17 + pgvector](https://img.shields.io/badge/PostgreSQL-17%20%2B%20pgvector%201.0.0-4169E1?logo=postgresql&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-0.167.0-009688?logo=fastapi&logoColor=white)

---

## The Real-World Problem

Imagine a SaaS knowledge-base platform that serves multiple business customers on shared infrastructure. Each customer stores embeddings representing its own documents, FAQs, and support articles.

Sharing a retrieval backend across customers introduces strict correctness, isolation, and reliability requirements:

- **Tenant isolation:** One tenant must never retrieve, inspect, or delete another tenant's vectors.
- **Numeric consistency:** Vectors must follow a predictable numeric representation so silent precision drift, overflow, or invalid values (`NaN`, `Infinity`, subnormals) do not corrupt scoring.
- **Deterministic ranking:** When two vectors share the exact same distance to a query, ranking must stay stable across requests and environments.
- **Snapshot consistency:** Concurrent writes or deletes should not produce inconsistent results within a single search.
- **Selective payload loading:** A search evaluates many candidate vectors but only needs to hydrate full JSONB metadata for the winning Top-K results.
- **Traffic protection:** API consumers and unauthenticated callers must not be able to overwhelm the service.

*(This scenario illustrates the engineering problem VectorForge is built to solve; it does not describe a specific production customer or incident.)*

---

## The Solution

VectorForge is a **retrieval backend** that accepts precomputed embeddings from a client application and enforces correctness and isolation guarantees across storage, search, authentication, and rate limiting.

1. **Client generates embeddings** using its own external embedding model or provider.
2. **Client sends vectors and metadata** to VectorForge over HTTP with a Bearer API key.
3. **VectorForge authenticates the tenant API key** (`vf_<public_id>.<secret>`) against its SHA-256 hash using a short-lived database session.
4. **Application validates the numeric contract**, enforcing strict finite IEEE-754 `float32` bounds, dimension matching (up to `16,000`), and distance-metric rules (for example, rejecting zero vectors on cosine similarity).
5. **PostgreSQL + `pgvector` performs exact similarity scoring** across the authenticated tenant's eligible vectors using `cosine` (`<=>`), `euclidean` (`<->`), or `manhattan` (`<+>`).
6. **Search executes inside a `REPEATABLE READ` snapshot** so concurrent modifications do not break consistency mid-query.
7. **Deterministic ordering resolves ties** by `(distance ASC, vector_id COLLATE "C" ASC)`.
8. **Winner-only metadata hydration** joins full `JSONB` metadata only for the winning Top-K rows via a CTE.
9. **Redis provides rate limiting and usage accounting** across pre-auth IP buckets, per-tenant and per-key request/search buckets, and daily usage counters.

> **Note:** VectorForge stores and retrieves **precomputed numeric vectors**. It does not include an embedding model, document parser, or end-to-end RAG application.

---

## Example: Multi-Tenant Customer Support Knowledge Base

*Illustrative use case — not a live customer deployment.*

- **Tenant A** provisions its own API key and creates a collection for its support-document embeddings.
- **Tenant B** provisions a separate API key and stores its own support-document embeddings.
- When **Tenant A** sends a search query, VectorForge authenticates the key, scopes every database query to Tenant A's `tenant_id`, scores only Tenant A's vectors, and returns the winning vector IDs, distances, and associated metadata.
- **Tenant B** searches the same service in isolation and cannot see or query Tenant A's collections or vectors.

```text
Tenant A (API Key A) ──► FastAPI ──► Auth & Rate Limit ──► PG + pgvector (tenant_id = A) ──► Top-K IDs + metadata
Tenant B (API Key B) ──► FastAPI ──► Auth & Rate Limit ──► PG + pgvector (tenant_id = B) ──► Top-K IDs + metadata
```

---

## Problem vs. Solution

| Problem | VectorForge Solution |
|---|---|
| Cross-tenant data exposure | Tenant-scoped API-key authentication and `tenant_id`-filtered queries on collections, vectors, and searches |
| Floating-point inconsistencies | Strict `float32` numeric validation (`NaN`/`Inf`/subnormal rejection, dimension-aware bounds) and canonical persistence/readback |
| Unstable ranking for equal distances | Deterministic `(distance ASC, vector_id COLLATE "C" ASC)` tie-breaking |
| Inconsistent reads during concurrent changes | Exact search executed inside PostgreSQL `REPEATABLE READ` snapshots |
| Unnecessary metadata loading | Winner-only `JSONB` metadata hydration via CTE join for only the Top-K rows |
| Excessive API traffic | Redis-backed pre-auth IP HMAC rate limiting and per-tenant / per-key request and search token buckets |

---

## Architecture

```mermaid
flowchart LR
    Client["Client Application"] -->|"HTTPS / HTTP + Bearer Key"| API["FastAPI API"]
    ExtModel["External Embedding Model\n(outside VectorForge)"] -.->|"Precomputed vectors"| Client
    API --> Auth["Tenant Authentication\n(SHA-256 API Key)"]
    API --> Redis["Redis 7\n(Rate Limits & Usage)"]
    Auth -->|"Short-lived session"| PG[("PostgreSQL 17\n+ pgvector 1.0.0")]
    API --> SearchSvc["VectorSearchService\n(REPEATABLE READ)"]
    SearchSvc --> Exact["Exact Top-K Retrieval\n(distance ASC, vector_id ASC)"]
    Exact --> PG
    PG -->|"Winner-only JSONB join"| Meta["Result Metadata"]
    Meta --> Client
```

For deeper architecture notes, see [ADR-0001](docs/adr/ADR-0001-postgresql-exact-vector-search-integration.md), [Vector Float32 API Contract](docs/vector_float32_api_contract.md), and the [Documentation Index](docs/README.md).

---

## Key Engineering Decisions

- **Why PostgreSQL + `pgvector`?** Keeps vector storage, relational tenant metadata, authentication tables, migrations, and transactional isolation in one well-understood database instead of operating a separate vector store from day one.
- **Why exact search instead of ANN initially?** Exact search guarantees 100% recall against the stored dataset with deterministic ordering, establishing a trustworthy correctness baseline before adding approximate indexes (`HNSW`/`IVFFlat`). *Trade-off:* exhaustive search evaluates every eligible vector, so query cost grows with collection size. Exact search is not a universal replacement for ANN indexes at very large scale.
- **Why `float32`?** Matches `pgvector`'s `vector` storage format and removes silent conversion surprises between API validation, Python processing, and PostgreSQL storage.
- **Why `REPEATABLE READ`?** Ensures a search sees a single consistent snapshot even while vectors are inserted or deleted concurrently.
- **Why deterministic tie-breaking?** Ordering by `(distance ASC, vector_id COLLATE "C" ASC)` prevents flaky rankings when multiple vectors produce identical distances.
- **Why Redis?** Supports atomic distributed rate limiting (pre-auth IP HMAC token buckets, per-tenant and per-key request/search token buckets) and daily usage counters without putting hot counter writes on PostgreSQL.
- **Why tenant-level API key isolation?** Each key belongs to a single tenant, is stored only as a SHA-256 hash (`vf_<public_id>.<secret>`), and binds every collection, vector, and search operation to that tenant.

---

## Performance and Engineering Proof

### Test Suite & CI Verification

Verified in [GitHub Actions CI run `50792400681`](https://github.com/pranaycodes13/VectorForge/actions/runs/50792400681):

| Check | Result |
|---|---|
| Unit tests (`tests/unit`) | **416 passed** |
| Integration tests (`tests/integration`) | **71 passed** |
| API tests (`tests/api`) | **154 passed** |
| **Total** | **641 passed** |
| Ruff lint (`ruff check .`) | **Passed** |
| Dependency consistency (`pip check`) | **Passed** |
| GitHub Actions CI | **Passed** |

### Synthetic Vector-Engine Benchmarks (Local Hardware Only)

*Local workstation measurement (8 GB RAM Windows 10, 4 Docker vCPUs / ~3.8 GiB Docker VM, deterministic seed `20261215`, `K = 10`). **Local benchmarks are not a production SLA.***

Progression across the same synthetic `22,008`-vector dataset comparing Python scalar search, Python vectorized search, and PostgreSQL `pgvector` exact search (see [pgvector_exact_comparison.md](benchmarks/results/pgvector_exact_2026-12-17/pgvector_exact_comparison.md)):

| Workload | Scalar Python p50 (ms) | Vectorized Python p50 (ms) | PostgreSQL `pgvector` Exact p50 (ms) |
|---|---:|---:|---:|
| `1,000 × 128` (A1) | 408.042 | 187.558 *(183.573 paired)* | **5.620** |
| `2,000 × 128` (B1) | 834.987 | 335.662 *(347.632 paired)* | **7.182** |
| `5,000 × 128` (A2) | 2,018.093 | 844.097 *(872.533 paired)* | **9.150** |
| `10,000 × 128` (A3) | 4,053.754 | 1,646.356 *(1,688.429 paired)* | **9.713** |
| `2,000 × 384` (B2) | 3,930.693 | 1,164.881 *(1,187.228 paired)* | **5.415** |
| `2,000 × 768` (B3) | 4,717.033 | 1,956.717 *(1,962.557 paired)* | **13.648** |

*Benchmark note:* The standalone Vectorized Python `p50` values are from the Step 15.6.15 comparison ([vectorforge_vectorized_comparison.md](benchmarks/results/vectorized_exact_search_2026-12-17/vectorforge_vectorized_comparison.md)). The parenthesized `paired` values are from the Step 15.6.16B report ([pgvector_exact_comparison.md](benchmarks/results/pgvector_exact_2026-12-17/pgvector_exact_comparison.md)), which ran Path A (`VectorSearchService.search` on `127.0.0.1:5435`) and Path B (PostgreSQL exact `<=>` Top-K query on `127.0.0.1:5436`) in paired, alternating execution against the same deterministic dataset and queries.

Across the tested synthetic queries, `pgvector` matched the `float64` reference ranking order `10/10` times with recall `1.0` and max absolute difference `≤ 7.411e-08`. Full reports live in [benchmarks/README.md](benchmarks/README.md).

### Local API Checks vs. Deployment Validation

- **Local API checks:** Small-dataset (`3`–`4` vectors) local HTTP rehearsals confirmed end-to-end auth, Redis rate limiting, and DB connectivity under loopback testing (`20` sequential cosine searches in RC3: `p50=21.185 ms`, `p95=25.584 ms`, RSS `88.04 MiB / 512 MiB`). These test runtime stability, not large-corpus throughput.
- **Deployment validation:** Container hardening and local TLS fixture checks are complete (details in [RC3 Release Status](docs/security/RC3_RELEASE_STATUS.md)). **Public production deployment has not been completed**, and live managed PostgreSQL / Redis TLS validation remains pending.

---

## Technology Stack

- **Backend:** Python 3.13, FastAPI, SQLAlchemy 2, Psycopg 3
- **Database:** PostgreSQL 17, `pgvector` 1.0.0
- **Caching and Rate Limiting:** Redis 7 (`redis-py`)
- **Validation:** Pydantic, NumPy
- **Migrations:** Alembic
- **Testing & Linting:** Pytest, Ruff
- **Infrastructure:** Docker, Docker Compose, GitHub Actions

*(Pinned dependency versions are maintained in [requirements.txt](requirements.txt) and [backend/requirements.prod.txt](backend/requirements.prod.txt).)*

---

## Quick Start (Windows / PowerShell)

> **Important:** The baseline [docker-compose.yml](docker-compose.yml) defines `postgres:17-alpine` without `pgvector`. Current Alembic migrations (`7f3c2a9b41e0`) require **PostgreSQL 17 with `pgvector 1.0.0`**. Use the `pgvector/pgvector:1.0.0-pg17` container command below for PostgreSQL and start only `vectorforge-redis` from Compose.

1. **Clone the repository and create a Python 3.13 virtual environment:**
   ```powershell
   git clone https://github.com/pranaycodes13/VectorForge.git
   cd VectorForge
   py -3.13 -m venv .venv
   .\.venv\Scripts\Activate.ps1
   pip install -r requirements.txt
   ```

2. **Start PostgreSQL 17 + `pgvector` 1.0.0 and Redis 7:**
   ```powershell
   docker run -d --name vectorforge-pgvector-dev `
     --mount "type=volume,source=vectorforge-pgdata-dev,target=/var/lib/postgresql/data" `
     -p 127.0.0.1:5436:5432 `
     -e POSTGRES_USER=vectorforge `
     -e POSTGRES_PASSWORD=change_me `
     -e POSTGRES_DB=vectorforge `
     pgvector/pgvector:1.0.0-pg17@sha256:5b07d56d9dff59b4dcfa6bb385f1870c9c4a2f30389bab4444e8d361e0739061

   docker compose up -d vectorforge-redis
   ```

3. **Configure environment variables before running migrations or the API:**
   ```powershell
   Copy-Item .env.example .env
   ```
   Edit `.env` locally to set these development values:
   ```env
   DATABASE_URL=postgresql+psycopg://vectorforge:change_me@127.0.0.1:5436/vectorforge
   VECTORFORGE_REDIS_URL=redis://127.0.0.1:6380/0
   ```
   These are **local development values only** and must not be used as production credentials. Never commit `.env`.

4. **Apply migrations and bootstrap a local tenant API key:**
   ```powershell
   cd backend
   ..\.venv\Scripts\python.exe -m alembic upgrade head
   ..\.venv\Scripts\python.exe -m scripts.bootstrap_tenant --tenant-name local-dev --key-name dev-key
   ```
   Save the printed API key (`vf_...`) — only its hash is persisted.

5. **Run the API server:**
   ```powershell
   ..\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8010
   ```

6. **Verify health endpoints:**
   - `http://127.0.0.1:8010/health` → `{"status":"ok","service":"vectorforge"}`
   - `http://127.0.0.1:8010/health/ready` → `{"status":"ready","checks":{"postgres":"ok","redis":"ok"}}`

For additional details, see [Local Development Setup](docs/development/LOCAL_SETUP.md) and [Local Staging Setup](docs/local_staging_setup.md).

---

## API Example

All collection, vector, and search endpoints require `Authorization: Bearer <API_KEY>`.

*Note: The 4-dimensional arrays below are illustrative numeric examples, not actual semantic embeddings.*

```powershell
# Set your issued API key in the current PowerShell session
$env:VECTORFORGE_API_KEY = "<your-issued-api-key>"
$headers = @{
    "Authorization" = "Bearer $env:VECTORFORGE_API_KEY"
    "Content-Type"  = "application/json"
}

# 1. Create a collection (dimension: 1..16000)
Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8010/collections" `
  -Headers $headers `
  -Body '{"name": "support_docs", "dimension": 4}'

# 2. Insert a vector with optional JSONB metadata
Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8010/collections/support_docs/vectors" `
  -Headers $headers `
  -Body '{"vector_id": "faq-001", "values": [0.5, 0.5, 0.5, 0.5], "metadata": {"category": "billing", "source": "faq"}}'

# 3. Run exact Top-K search (metric: cosine | euclidean | manhattan)
Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8010/collections/support_docs/search" `
  -Headers $headers `
  -Body '{"query": [0.5, 0.5, 0.5, 0.5], "k": 5, "metric": "cosine"}'
```

**Key request rules:**
- **Authentication:** Every collection, vector, and search request requires a valid `Authorization: Bearer vf_<public_id>.<secret>` header.
- **Dimensions:** Collections accept dimensions `1..16000`. Inserted vectors and search queries must match the collection's exact dimension.
- **Distance metrics:** `cosine`, `euclidean`, and `manhattan`. Zero vectors are valid for `euclidean` and `manhattan` but rejected with HTTP `422` for `cosine`.
- **Metadata:** Stored as JSONB per vector and returned in full only for the winning Top-K search results (`k` bounded to `1..1000`).

### Implemented Routes
- **Health & metrics:** `GET /health`, `GET /health/ready`, `GET /metrics`
- **Collections:** `POST /collections`, `GET /collections`, `GET /collections/{collection_name}`, `DELETE /collections/{collection_name}`
- **Vectors:** `POST /collections/{collection_name}/vectors`, `POST /collections/{collection_name}/vectors/batch`, `GET /collections/{collection_name}/vectors/{vector_id}`, `DELETE /collections/{collection_name}/vectors/{vector_id}`
- **Search:** `POST /collections/{collection_name}/search`

---

## Scope and Limitations

- **Retrieval backend only:** VectorForge accepts precomputed embeddings. It does not provide an embedding model, text chunking, document parsing, or a complete RAG application.
- **Exact search only:** The current search path evaluates every eligible vector in the target collection rather than using ANN indexes (`HNSW`/`IVFFlat`). Query cost grows with collection size.
- **No public production deployment yet:** Local qualification is complete, but a public production deployment has **not** been executed.
- **Residual RC3 container security findings (unresolved):** Per [RC3 Release Status](docs/security/RC3_RELEASE_STATUS.md) and [RC3 Residual CVE Owner Risk Acceptance](docs/rc3_residual_cve_owner_risk_acceptance.md), Trivy `v0.77.0` (`2026-12-19`) reports `0` CRITICAL CVEs, `0` fixable CVEs, and `0` Python runtime package CVEs, but **`51` binary-package HIGH finding records across `15` unique unfixed upstream Debian Trixie `13.8` CVEs** (`util-linux`, `sqlite3`, `ncurses`, `systemd`, `acl`, `dpkg`, `perl`). All `15` CVEs remain `PENDING` explicit owner risk acceptance (or upstream Debian Trixie security fixes).
- **Pending managed infrastructure verification:** Live managed PostgreSQL (`sslmode=verify-full`) and Redis (`rediss://`) endpoint validation, along with any future managed-provider compatibility check, remains pending.

---

## Detailed Documentation

Release qualification artifacts, security findings, and operational runbooks live in `docs/`:

- [Documentation Index](docs/README.md)
- [RC3 Security and Deployment Status](docs/security/RC3_RELEASE_STATUS.md)
- [RC3 Residual CVE Owner Risk Acceptance](docs/rc3_residual_cve_owner_risk_acceptance.md)
- [Production Deployment Guide](docs/deployment_production.md)
- [API Key Authentication](docs/api_key_authentication.md)
- [Rate Limiting](docs/rate_limiting.md)
- [Metrics and Observability](docs/metrics_observability.md)
- [Database Connection Reliability](docs/database_connection_reliability.md)
- [Benchmarks Overview](benchmarks/README.md)

## Environment Templates

Tracked templates contain placeholders only and are safe to commit. Local `.env` files are gitignored and must never be committed:

- [.env.example](.env.example) — local development
- [.env.local-staging.example](.env.local-staging.example) — local loopback staging rehearsal
- [.env.production.example](.env.production.example) — production template using mounted secret files and TLS CA paths

## License

No `LICENSE` file currently exists in this repository; licensing remains open for explicit repository-owner selection.
