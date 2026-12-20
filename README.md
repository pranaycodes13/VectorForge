# VectorForge — Exact Vector Search Engine on PostgreSQL + pgvector

**Current Release Candidate:** `vectorforge-api:15.6.26-rc3` (`sha256:38f558affd1a3fb041aa3a6f99496eebfae446d02adb1133f6555cf022c41dfb`)  
**Schema Revision:** Alembic `7f3c2a9b41e0` (PostgreSQL `17.12` + `pgvector` `1.0.0`)  
**Deployment Status:** Locally qualified (`PASS WITH GAPS`); **Public Production Release: `HOLD`**

---

## Project Overview

VectorForge is a multi-tenant exact vector similarity search API and persistence engine built with FastAPI, SQLAlchemy 2, Psycopg 3, PostgreSQL 17 + `pgvector`, and Redis.

Rather than introducing approximate nearest-neighbor (ANN) indexes (`HNSW`/`IVFFlat`) before strict correctness guarantees are needed, VectorForge prioritizes **exact brute-force retrieval** inside PostgreSQL `REPEATABLE READ` snapshots. Every eligible vector in a tenant-owned collection is evaluated so results satisfy exact Top-K recall with deterministic `(distance ASC, vector_id COLLATE "C" ASC)` ordering.

## Problem Statement

Multi-tenant vector workloads often suffer from silent numeric drift, non-deterministic tie ordering, cross-tenant data leakage, and expensive Python-side row deserialization. VectorForge addresses this by combining:
- A strict IEEE-754 `float32` numeric validation contract (dimension bounds up to `16,000`, overflow/underflow/non-finite rejection with HTTP `422`),
- Database-side exact Top-K scoring via `pgvector` inside `REPEATABLE READ` snapshots,
- Winner-only `JSONB` metadata hydration in PostgreSQL, and
- Tenant-scoped SHA-256 Bearer API key authentication with Redis-backed rate limiting and usage accounting.

## Key Features

- **Exact Vector Similarity Search:** Exhaustive, non-approximate exact Top-K search inside PostgreSQL (`VectorRepository.search_vectors`), preserving `VectorSearchService` fallback batch streaming compatibility.
- **Three Supported Distance Metrics:** `cosine` (`<=>`), `euclidean` (`<->` L2), and `manhattan` (`<+>` L1), preserving exact zero-vector rules (`200` for Euclidean/Manhattan, `422` for Cosine zero query or candidate).
- **Strict `float32` Numeric Contract:** Enforces finite JSON numbers, strict subnormal/underflow rejection, dimension-aware upper bounds (`M_D`), and canonical `float32` persistence and readback.
- **Tenant Isolation & API-Key Authentication:** Per-tenant isolation on all collection, vector, and search queries using `vf_<public_id>.<secret>` Bearer keys verified via SHA-256 hashes and constant-time HMAC digests.
- **Deterministic Top-K & Keyset Batch Pagination:** Deterministic `(distance ASC, vector_id COLLATE "C" ASC)` tie-breaking, bounded `k` (`1..1000`), and keyset pagination support in the repository batch iterator.
- **Snapshot Consistency & Winner-Only Hydration:** Search executes under `REPEATABLE READ` isolation; full `JSONB` metadata is fetched only for the winning `K` rows via CTE join.
- **Redis Rate Limiting & Usage Accounting:** Pre-auth IP HMAC token buckets, per-tenant and per-key request/search token buckets, and daily usage counters.
- **Observability & Hardening:** Prometheus `/metrics` (blocked on external Caddy reverse proxy), `/health` & `/health/ready`, structured JSON logs with `X-Request-ID`, non-root `10001:10001` read-only Docker runtime (`pip`/`ensurepip` stripped in RC3), `_FILE` secret support, and custom-format PostgreSQL backup/verification CLIs.

## Architecture

```mermaid
flowchart LR
    Client["Client Application"] -->|"HTTPS TLS 1.3"| Caddy["Caddy Reverse Proxy (/metrics -> 404)"]
    Caddy -->|"HTTP :8010 (proxy headers)"| FastAPI["FastAPI Application (UID 10001, ro-rootfs)"]
    FastAPI -->|"HMAC IP Check / Rate Limit / Usage"| Redis["Redis 7 (TLS rediss:// + CA verify)"]
    FastAPI -->|"SHA-256 API Key Auth"| Auth["AuthService"]
    Auth -->|"Tenant Check"| PG[("PostgreSQL 17 + pgvector 1.0.0\n(sslmode=verify-full)")]
    FastAPI -->|"Collection & Vector Validation"| SearchSvc["VectorSearchService\n(REPEATABLE READ Snapshot)"]
    SearchSvc -->|"Exact Top-K CTE + Winner-Only JSONB Join"| PG
    FastAPI -->|"Internal Scrape Only"| Prom["Prometheus (/metrics) & JSON Logs"]
```

For full design context, see [ADR-0001](docs/adr/ADR-0001-postgresql-exact-vector-search-integration.md) and [docs/README.md](docs/README.md).

## Technology Stack (Pinned Versions)

From [requirements.txt](requirements.txt) and [backend/requirements.prod.txt](backend/requirements.prod.txt):

| Component | Version |
|---|---|
| Python | `3.13` (`3.13.18` in RC3) |
| FastAPI | `0.167.0` |
| Uvicorn | `0.56.0` |
| SQLAlchemy | `2.1.10` |
| Psycopg / Psycopg-binary | `3.3.10` |
| Alembic | `1.20.1` |
| pgvector (Python) | `0.5.1` |
| NumPy | `2.5.5` |
| Pydantic / Pydantic-Settings | `2.14.4` / `2.16.4` |
| Redis (redis-py) | `8.2.0` |
| Prometheus Client | `0.26.0` |
| PostgreSQL / pgvector (server) | `17.12` / `pgvector 1.0.0` |
| Redis (server) | `7.4.12` (`redis:7-alpine`) |
| Ruff / Pytest (dev) | `0.17.7` / `9.2.0` |

## Local Development Installation (Windows / PowerShell)

> **Context Note:** Local development and CI/RC3 deployments use separate configuration contexts. The baseline [docker-compose.yml](docker-compose.yml) runs `postgres:17-alpine` + `redis:7-alpine` (legacy float64 schema pre-`7f3c2a9b41e0`), whereas the current `7f3c2a9b41e0` schema requires PostgreSQL 17 with `pgvector` (`pgvector/pgvector:1.0.0-pg17`). See [docs/development/LOCAL_SETUP.md](docs/development/LOCAL_SETUP.md) for full details.

1. **Clone and create Python 3.13 virtual environment:**
   ```powershell
   git clone <your-repo-url> VectorForge
   cd VectorForge
   py -3.13 -m venv .venv
   .\.venv\Scripts\Activate.ps1
   pip install -r requirements.txt
   ```

2. **Start PostgreSQL 17 + `pgvector` `1.0.0` and Redis 7 (isolated local ports):**
   ```powershell
   # Option A: Start baseline Redis from docker-compose.yml (port 6380) and a pgvector 1.0.0 PG17 container on 5435
   docker run -d --name vectorforge-pgvector-dev -p 127.0.0.1:5435:5432 `
     -e POSTGRES_USER=vectorforge -e POSTGRES_PASSWORD=change_me -e POSTGRES_DB=vectorforge `
     pgvector/pgvector:1.0.0-pg17@sha256:5b07d56d9dff59b4dcfa6bb385f1870c9c4a2f30389bab4444e8d361e0739061
   docker compose up -d vectorforge-redis
   ```

3. **Configure environment safely from `.env.example`:**
   ```powershell
   Copy-Item .env.example .env
   # Edit .env locally with your non-production passwords/URLs (never commit .env)
   ```

4. **Apply Alembic migrations & bootstrap a local tenant key:**
   ```powershell
   cd backend
   ..\.venv\Scripts\python.exe -m alembic upgrade head
   ..\.venv\Scripts\python.exe -m scripts.bootstrap_tenant --tenant-name local-dev --key-name dev-key
   ```

5. **Run the API and tests:**
   ```powershell
   ..\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8010
   ```

## Environment Variables

Configure via `.env` (local) or protected secret files (staging/production). Reference templates: [.env.example](.env.example), [.env.local-staging.example](.env.local-staging.example), [.env.production.example](.env.production.example).

| Variable | Description |
|---|---|
| `DATABASE_URL` / `DATABASE_URL_FILE` | PostgreSQL `postgresql+psycopg://...` DSN or path to secret file (never configure both). Production requires `sslmode=verify-full&sslrootcert=...`. |
| `VECTORFORGE_REDIS_URL` / `VECTORFORGE_REDIS_URL_FILE` | Redis `redis://` or `rediss://` URL or secret file path. Production requires `rediss://...&ssl_cert_reqs=required&ssl_ca_certs=...`. |
| `VECTORFORGE_ENVIRONMENT` | Runtime mode: `local`, `development`, `test`, `staging`, or `production`. |
| `VECTORFORGE_ALLOW_LOCAL_REDIS_DEFAULT` | `true` allowed only when `VECTORFORGE_ENVIRONMENT=local`; must be `false` in staging/production. |
| `VECTORFORGE_ALLOWED_HOSTS` | Trusted `Host` header allowlist (no `*` in staging/production). |
| `VECTORFORGE_TRUSTED_PROXY_CIDRS` | Confirmed reverse-proxy ingress CIDR(s) for forwarded client IP parsing. |
| `VECTORFORGE_PREAUTH_IP_HASH_SECRET` | `>=32`-byte random HMAC secret for privacy-preserving pre-auth IP rate-limit keys. |
| `VECTORFORGE_DOCS_ENABLED` | Set `false` in staging/production to disable `/docs` and `/redoc`. |

## API & Search Examples

All collection, vector, and search endpoints require `Authorization: Bearer <API_KEY>`. Health endpoints (`/health`, `/health/ready`) and internal `/metrics` are unauthenticated (and Caddy blocks `/metrics` with `404` on external ingress).

```bash
# Export your issued API key in your local shell environment first:
# export VECTORFORGE_API_KEY="<your-issued-api-key>"

# 1. Create a collection
curl -s -X POST http://127.0.0.1:8010/collections \
  -H "Authorization: Bearer $VECTORFORGE_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"name": "documents", "dimension": 4}'

# 2. Insert a single vector (float32 quantized on ingest)
curl -s -X POST http://127.0.0.1:8010/collections/documents/vectors \
  -H "Authorization: Bearer $VECTORFORGE_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"vector_id": "doc-1", "values": [0.5, 0.5, 0.5, 0.5], "metadata": {"category": "guide"}}'

# 3. Execute exact Top-K search (metric: cosine | euclidean | manhattan)
curl -s -X POST http://127.0.0.1:8010/collections/documents/search \
  -H "Authorization: Bearer $VECTORFORGE_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "query": [0.5, 0.5, 0.5, 0.5],
    "k": 5,
    "metric": "cosine"
  }'
```

Supported routes:
- `GET /health`, `GET /health/ready`, `GET /metrics`
- `POST /collections`, `GET /collections`, `GET /collections/{collection_name}`, `DELETE /collections/{collection_name}`
- `POST /collections/{collection_name}/vectors`, `POST /collections/{collection_name}/vectors/batch`, `GET /collections/{collection_name}/vectors/{vector_id}`, `DELETE /collections/{collection_name}/vectors/{vector_id}`
- `POST /collections/{collection_name}/search`

## Testing

Step 15.6.26 RC3 qualification baseline (verified locally on Windows 10 against isolated PostgreSQL `17.12` + `pgvector 1.0.0` and isolated Redis `7.4.12`):
- **Unit tests (`tests/unit`):** `418 passed` (`0` failed, `0` skipped)
- **Integration tests (`tests/integration`):** `69 passed` (`0` failed, `0` skipped)
- **API tests (`tests/api`):** `154 passed` (`0` failed, `0` skipped)
- **Total:** **`641 passed`** (`ruff check .` exit `0`, `pip check` exit `0`)

## Performance (Local Hardware Benchmarks Only)

*Hardware note: Measured on a local 8 GB RAM Windows 10 workstation (`4` Docker vCPUs / `~3.8 GiB` Docker VM). These results do not constitute a production SLA.*

### 1. Synthetic `22,008`-Vector Exact-Search Engine Benchmark (Step 15.6.13 -> 15.6.15 -> 15.6.16B)

| Workload | Step 15.6.13 Scalar p50 (ms) | Step 15.6.15 Vectorized Python p50 (ms) | Step 15.6.16B PostgreSQL `pgvector` Exact p50 (ms) |
|---|---:|---:|---:|
| `1,000 × 128` (A1) | `408.042` | `187.558` (`183.573` paired) | `5.620` |
| `2,000 × 128` (B1) | `834.987` | `335.662` (`347.632` paired) | `7.182` |
| `5,000 × 128` (A2) | `2,018.093` | `844.097` (`872.533` paired) | `9.150` |
| `10,000 × 128` (A3) | `4,053.754` | `1,646.356` (`1,688.429` paired) | `9.713` |
| `2,000 × 384` (B2) | `3,930.693` | `1,164.881` (`1,187.228` paired) | `5.415` |
| `2,000 × 768` (B3) | `4,717.033` | `1,956.717` (`1,962.557` paired) | `13.648` |

### 2. Local Staging API Load & RC3 Validation Checks (Small `3`–`4` Vector Datasets)
- **Step 15.6.23 (`3`-vector staging dataset, RC1 over local HTTP):** `95` timed read-only search requests (`1`–`4` VUs) -> `0` errors; `p50` `25.09 ms` (1 VU) to `52.04 ms` (4 VUs). *Limited to 3 vectors; demonstrates runtime HTTP/DB/Redis stability rather than large-corpus throughput.*
- **Step 15.6.26 (`vectorforge-api:15.6.26-rc3`, isolated local container):** `20` sequential cosine searches -> `p50=21.185 ms`, `p95=25.584 ms`, container RSS `88.04 MiB / 512 MiB`.

## Deployment Status

- **`vectorforge-api:15.6.26-rc3`** is **locally qualified (`PASS WITH GAPS`)**: `0` CRITICAL CVEs, `0` fixable CVEs, `0` Python runtime CVEs, `0` secrets detected, non-root `10001:10001`, read-only rootfs, and local PostgreSQL/Redis TLS fixture validation passed.
- **Public Production Deployment:** **`HOLD` (NOT DEPLOYED)**.
  - Managed PostgreSQL (`sslmode=verify-full`) and Managed Redis (`rediss://`) endpoints/CA bundles are **not yet provisioned or tested**.
  - `51` upstream unfixed Debian Trixie `13.8` HIGH findings across `15` unique CVEs await explicit owner risk acceptance (`docs/rc3_residual_cve_owner_risk_acceptance.md`) or future Debian security patches.
  - Pre-production Supabase + `pgvector 1.0.0` compatibility remains unverified.

## Roadmap

1. Provision managed pre-production PostgreSQL (`sslmode=verify-full`) and Redis (`rediss://`) endpoints with CA bundles, and evaluate Supabase compatibility where relevant.
2. Complete owner risk-acceptance review for the 15 Debian Trixie HIGH CVEs (or rebuild RC4 when upstream Debian Trixie patches ship).
3. Run live managed TLS verification and controlled RC3 managed-staging acceptance tests.
4. Execute pre-cutover backup, Strategy B rollback drill, and explicit owner `GO` sign-off prior to public production ingress.

## License

No `LICENSE` file currently exists in this repository; licensing remains open for explicit repository-owner selection.

## Contributions

1. Create an isolated branch from `master`.
2. Ensure `ruff check .` (from `backend/`), `pip check`, and `pytest tests/unit -q` pass without committing `.env*` secrets, `.dump` files, keys, or external backup artifacts.
3. Open a pull request describing schema, security, and test impact.
