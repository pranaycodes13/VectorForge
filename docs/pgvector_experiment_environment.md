# VectorForge Disposable pgvector PostgreSQL Environment (Step 15.6.16A)

## 1. Purpose

In Step 15.6.16, read-only inspection showed that the existing `vectorforge-postgres` container (`postgres:17-alpine`, PostgreSQL `17.12`) does not include the `pgvector` (`vector`) extension. To evaluate PostgreSQL-side exact cosine search (`<=>`) without modifying, rebuilding, or restarting `vectorforge-postgres`, a separate disposable PostgreSQL 17 + `pgvector` container was provisioned on isolated Docker network, volume, credentials, and loopback port.

This milestone covers **infrastructure provisioning and extension verification only** — no benchmark vectors have been copied, no benchmarks have been run, and no ANN indexes (`HNSW`/`IVFFlat`) have been created.

---

## 2. Image & Container Specifications

| Component | Value |
|---|---|
| **Image Tag** | `pgvector/pgvector:1.0.0-pg17` |
| **Immutable Digest** | `pgvector/pgvector@sha256:5b07d56d9dff59b4dcfa6bb385f1870c9c4a2f30389bab4444e8d361e0739061` |
| **Image ID** | `sha256:5b07d56d9dff59b4dcfa6bb385f1870c9c4a2f30389bab4444e8d361e0739061` |
| **OS / Architecture** | `linux/amd64` (Image size `172,481,860` bytes / `164.5 MiB`) |
| **Container Name** | `vectorforge-pgvector-experiment` (`014d3f244a54621864379727dbe7369fe7cf5962ea8984e87e034a3d7478b3b2`) |
| **PostgreSQL Version** | `PostgreSQL 17.12 (Debian 17.12-1.pgdg13+1) on x86_64-pc-linux-gnu` |
| **Memory / Shm Limits** | `--memory 512m` (`536,870,912` B), `--shm-size 128m` (`134,217,728` B) |
| **Restart Policy / Security** | `no`, `--security-opt no-new-privileges:true`, no privileged mode |
| **Host Loopback Binding** | `127.0.0.1:5436 -> 5432/tcp` |

---

## 3. Database & pgvector Extension

| Setting | Observed Value |
|---|---|
| **Database Name** | `vectorforge_pgvector_experiment` |
| **Encoding** | `UTF8` |
| **Default Transaction Isolation** | `read committed` |
| **Max Connections / Shared Buffers** | `100` / `128MB` |
| **Initial Size (with `vector` enabled)** | `7,993,011` bytes (`7,806 kB`) |
| **Experimental Schema** | `pgvector_experiment` (owned by `vectorforge_pgvector_admin`) |
| **`pg_extension` (`vector`)** | Version `1.0.0` |
| **Vector Data Type & Cosine Operator** | `vector`, `<=>` (`(vector, vector) -> double precision`) |
| **Available Opclasses** | `btree/vector_ops`, `hnsw/vector_{cosine,ip,l1,l2}_ops`, `ivfflat/vector_{cosine,ip,l2}_ops` *(none instantiated)* |

Verified in a rolled-back transaction (`CREATE TEMP TABLE ...`) that `[1,0,0] <=> [1,0,0] = 0.0`, `[1,0,0] <=> [0,1,0] = 1.0`, and `[1,0,0] <=> [-1,0,0] = 2.0`, leaving zero permanent tables or rows.

---

## 4. Roles & Least-Privilege Permissions

- **External Secret Directory (outside Git, owner-only NTFS ACLs):** `<external-backup-root>\pgvector-experiment`
  - `postgres_password.txt`: mounted read-only at `/run/secrets/postgres_password` via `POSTGRES_PASSWORD_FILE` (never in environment variable values).
  - `runtime_password.txt`: runtime role password file.
- **Admin Role (`vectorforge_pgvector_admin`):** Container superuser/owner for extension installation, schema provisioning, and future seeding.
- **Runtime Role (`vectorforge_pgvector_app`):**
  - `LOGIN`, `NOSUPERUSER`, `NOCREATEDB`, `NOCREATEROLE`, `NOREPLICATION`, `NOBYPASSRLS`, `NOINHERIT`, `CONNECTION LIMIT 4`, `0` role memberships, owns no objects.
  - Granted `CONNECT` on `vectorforge_pgvector_experiment`, `USAGE` on schema `pgvector_experiment`, and `ALTER DEFAULT PRIVILEGES FOR ROLE vectorforge_pgvector_admin IN SCHEMA pgvector_experiment GRANT SELECT ON TABLES TO vectorforge_pgvector_app`.
  - Verified: `SELECT` / `<=>` queries succeed as `vectorforge_pgvector_app`, while `CREATE TABLE` in both `pgvector_experiment` and `public` is rejected with `InsufficientPrivilege`.

---

## 5. Docker Network, Volume & Isolation Findings

- **Docker Volume:** `vectorforge-pgvector-experiment-data` mounted at `/var/lib/postgresql/data` (fresh volume; no original PostgreSQL volumes touched).
- **Docker Network:** `vectorforge-pgvector-experiment-net` (`bridge`, non-overlapping subnet `172.28.0.0/24`).
  - Only endpoint attached: `vectorforge-pgvector-experiment` (`172.28.0.2/32`).
  - Not attached to `vectorforge_default`, Redis, AgentFlow, or AsciiDoc networks.
- **Windows Loopback Verification:**
  - `netstat -ano` confirms `127.0.0.1:5436` is `LISTENING` (no `0.0.0.0` binding).
  - Direct Psycopg connection to `127.0.0.1:5436` succeeded; TCP connection attempt to host LAN IP (`192.168.1.5:5436`) timed out / was blocked.

---

## 6. Known Limitations

- A non-internal Docker bridge network (`vectorforge-pgvector-experiment-net`) provides **organizational network separation** from other containers, not cryptographic or complete outbound egress isolation.
- The container's `POSTGRES_USER` (`vectorforge_pgvector_admin`) runs with `Config.User = null` (PostgreSQL entrypoint drops privileges from `root` to `postgres` via `gosu`, as standard for official PostgreSQL Docker images).
- `pgvector` `vector` elements are single-precision `float32`, whereas VectorForge's existing implementation uses `float64`; precision trade-offs will be evaluated in Step 15.6.16B.

---

## 7. Next Phase Instructions (Step 15.6.16B — Dataset Seeding & Exact Query Experiment)

1. Connect **read-only** to source `vectorforge_benchmark` on `127.0.0.1:5435` using `vectorforge_benchmark_app` inside a `BEGIN READ ONLY` transaction to stream the existing 22,008 vectors (7 collections).
2. Connect as `vectorforge_pgvector_admin` to `127.0.0.1:5436/vectorforge_pgvector_experiment` to create dimension-specific tables (`vectors_16`, `vectors_128`, `vectors_384`, `vectors_768`) inside schema `pgvector_experiment` (with B-tree identity/collection indexes only — no HNSW or IVFFlat indexes) and bulk-load in bounded batches.
3. Run exact `<=>` queries using `vectorforge_pgvector_app` (`SELECT`-only) and compare against both the float64 and float32-quantized independent oracles and Step 15.6.15 vectorized Python exact search.
