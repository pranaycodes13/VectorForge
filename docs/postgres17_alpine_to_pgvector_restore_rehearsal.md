# PostgreSQL 17 Alpine-to-Debian (`pgvector`) Cluster Migration & DR Rehearsal (Step 15.6.19)

**Date:** 2026-12-18  
**Rehearsal Scope:** Cross-image logical dump & restore rehearsal from `postgres:17-alpine` (`musl`) and disposable `pgvector/pgvector:1.0.0-pg17` (`glibc`) into an isolated target cluster (`vectorforge-pgvector-dr-rehearsal`, `127.0.0.1:5437`). Zero source databases, roles, containers, or application files were modified.

---

## 1. Source & Target Environments

### Original Alpine Source (`vectorforge-postgres`)
- **Container / ID:** `vectorforge-postgres` (`fb9485aad1bc85638802ffaf1fbd6b887af1198367d4fbfcbea5d37a63159f0b`)
- **Image:** `postgres:17-alpine` (`sha256:69bacad2d537e24ac7f3e54cf875c3f0c2e8a985a40db3f63d27ab777748cd67`)
- **Server Version:** `PostgreSQL 17.12 on x86_64-pc-linux-musl, compiled by gcc (Alpine 15.2.0) 15.2.0, 64-bit`
- **Database Locale:** `UTF8`, `LC_COLLATE = en_US.utf8`, `LC_CTYPE = en_US.utf8`, `datlocprovider = c`, `datcollversion = NULL`

### Existing `pgvector` Experiment Source (`vectorforge-pgvector-experiment`)
- **Container / ID:** `vectorforge-pgvector-experiment` (`014d3f244a54621864379727dbe7369fe7cf5962ea8984e87e034a3d7478b3b2`)
- **Host Port:** `127.0.0.1:5436` | **Database:** `vectorforge_pgvector_experiment` (`22,008` vectors, `vector` `1.0.0`)

### Target Debian `pgvector` DR Cluster (`vectorforge-pgvector-dr-rehearsal`)
- **Image Tag:** `pgvector/pgvector:1.0.0-pg17`
- **Verified RepoDigest:** `pgvector/pgvector@sha256:5b07d56d9dff59b4dcfa6bb385f1870c9c4a2f30389bab4444e8d361e0739061`
- **Local Image ID:** `sha256:5b07d56d9dff59b4dcfa6bb385f1870c9c4a2f30389bab4444e8d361e0739061` (`linux/amd64`, `172,481,860` bytes)
- **Server Version:** `PostgreSQL 17.12 (Debian 17.12-1.pgdg13+1) on x86_64-pc-linux-gnu, compiled by gcc (Debian 14.2.0-19) 14.2.0, 64-bit`
- **Available Image Locales (`locale -a`):** `C`, `C.utf8`, `en_US.utf8`, `POSIX`
- **Target Isolation:** Container ID `7263140c95e303a30d82028186b24c3c77771db7ac33fed4e90d3e49c66384c7`, `--memory 512m`, `--shm-size 128m`, `--restart no`, `--security-opt no-new-privileges:true`, dedicated volume `vectorforge-pgvector-dr-data`, dedicated network `vectorforge-pgvector-dr-net` (endpoint count `1`), host loopback `127.0.0.1:5437` only.

---

## 2. Client Tooling Compatibility (`PG 18.6` Host vs `PG 17.12` Clusters)

- Host inspection detected `C:\Program Files\PostgreSQL\18\bin\pg_dump.exe` (`pg_dump (PostgreSQL) 18.6`).
- To guarantee strict PostgreSQL 17 client compatibility without modifying [backup_postgres.py](../backend/scripts/backup_postgres.py) or [verify_postgres_backup.py](../backend/scripts/verify_postgres_backup.py), backups and restores invoked `--pg-dump-bin` / `--pg-restore-bin` wrappers backed by `pgvector/pgvector@sha256:5b07d56d9dff59b4dcfa6bb385f1870c9c4a2f30389bab4444e8d361e0739061`:
  - `pg_dump (PostgreSQL) 17.12 (Debian 17.12-1.pgdg13+1)`
  - `pg_restore (PostgreSQL) 17.12 (Debian 17.12-1.pgdg13+1)`

---

## 3. External Archives Created (`<external-backup-root>\pgvector-dr-rehearsal-20261218`)

Directory secured with owner-only NTFS permissions (`<host-owner>:(OI)(CI)(F)`, inheritance disabled).

| Source Database | Source Role Used | Archive Filename | Size (Bytes) | SHA-256 | Alembic / Extension |
|---|---|---|---:|---|---|
| `vectorforge` | `vectorforge` | `vf_pg_20261218T163152Z_ae13932a.dump` | `11,281` | `d5266329f22d46243bfbb034bad7ad38f60f6d11ef7214fce416ccb3eb55941f` | `04e499ce2ac0` |
| `vectorforge_staging` | `vectorforge_staging_app` *(non-superuser)* | `vf_pg_20261218T163209Z_c9778ba0.dump` | `13,071` | `e1cd5edd0fae616388563b9e585829af5f28f45e7feff2d41ebde1dc9591007b` | `04e499ce2ac0` |
| `vectorforge_benchmark` | `vectorforge_benchmark_app` *(SELECT-only)* | `vf_pg_20261218T163220Z_9ec2dada.dump` | `43,153,798` | `5c7780260cec9a465d6da4eef33633306f69155bb1ac567a75875b64f3859944` | `04e499ce2ac0` |
| `vectorforge_pgvector_experiment` | `vectorforge_pgvector_admin` | `vf_pg_20261218T163317Z_b1e5d417.dump` | `21,920,620` | `09f516d6b2707e0e5851edfffdccf6899f0013547370ef1c17fa46d9322bd3e8` | `vector 1.0.0` |

### `pgvector` Archive TOC Verification (`pg_restore --list`)
Confirmed presence of:
- `7; 2615 16734 SCHEMA - pgvector_experiment vectorforge_pgvector_admin`
- `2; 3079 16390 EXTENSION - vector`
- `3691; 0 0 COMMENT - EXTENSION vector`
- All four `pgvector_experiment.vectors_{16,128,384,768}` tables, `TABLE DATA`, `_pkey` constraints, table ACLs, and `DEFAULT ACL` entry (`21` TOC entries total).

---

## 4. Target Role Preparation & Ownership Model

Because PostgreSQL per-database custom dumps exclude cluster-global `pg_roles` definitions, required roles were pre-created on `vectorforge-pgvector-dr-rehearsal` with least-privilege attributes (`NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT`) and fresh DR-only passwords (stored strictly in the protected `secrets/` directory, never copied from source):
- Owner roles (`NOLOGIN`): `vectorforge`, `vectorforge_pgvector_admin`, `vectorforge_staging_bootstrap`, `vectorforge_staging_ops`.
- Runtime `LOGIN` roles: `vectorforge_staging_app` (conn limit `6`), `vectorforge_benchmark_app` (conn limit `10`), `vectorforge_pgvector_app` (conn limit `4`).
- `verify_postgres_backup.py --restore` runs without `--no-owner`, preserving source table ownership (`vectorforge` for legacy tables; `vectorforge_pgvector_admin` for `pgvector_experiment`) and ACL grants (`vectorforge_benchmark_app`, `vectorforge_staging_*`, `vectorforge_pgvector_app`).

---

## 5. Restore Drill Outcomes (`verify_postgres_backup.py --restore`)

All target DBs were pre-created empty with `UTF8`, `LC_COLLATE = 'en_US.utf8'`, `LC_CTYPE = 'en_US.utf8'`, `TEMPLATE template0`, **without** running `CREATE EXTENSION vector` manually beforehand:

| Source DB | Target DB (`127.0.0.1:5437`) | `verify_postgres_backup.py` Result | Data & Schema Integrity vs Source |
|---|---|---|---|
| `vectorforge` | `vectorforge_restore_test_d5266329` | **`rc=0` (`VERIFIED`, `04e499ce2ac0`)** | Exact match: `2` tenants, `6` API keys, `3` collections, `5` `float64` vectors, all 20 constraints, 11 indexes, exact `float64`+JSONB SHA-256 (`a8ee47ce...`) |
| `vectorforge_staging` | `vectorforge_restore_test_e1cd5edd` | **`rc=0` (`VERIFIED`, `04e499ce2ac0`)** | Exact match: `2` tenants, `3` API keys, `0` collections, `0` vectors, all 20 constraints, 11 indexes, SHA-256 match |
| `vectorforge_benchmark` | `vectorforge_restore_test_5c778026` | **`rc=0` (`VERIFIED`, `04e499ce2ac0`)** | Exact match: `1` tenant, `4` API keys, `7` collections, `22,008` `float64` vectors, exact `float64`+JSONB SHA-256 (`8f231d1b...`) |
| `vectorforge_pgvector_experiment` | `vectorforge_restore_test_09f516d6` | **`rc=1` *(hardcoded public-table check limitation)*; `pg_restore` succeeded** | `CREATE EXTENSION vector 1.0.0` executed cleanly by `pg_restore`; `<=>`, `<->`, `<+>` present; `22,008` `float32` vectors across 4 tables; 4 B-tree PKs (`0` ANN indexes); exact per-table `float32` SHA-256 and tie-probe distances |

### Verifier Script Limitation Identified (`Step O`)
- `verify_postgres_backup.py` hardcodes a post-restore check in `schemaname = 'public'` requiring `{'alembic_version', 'api_keys', 'collections', 'tenants', 'vectors'}` (`lines 216-227`).
- Consequently, `pg_restore --single-transaction` completed cleanly for `vectorforge_pgvector_experiment` (restoring `vector 1.0.0` and all 22,008 vectors), and then `verify_postgres_backup.py` exited `1` (`Restored database is missing expected tables: ...`) solely because the experiment DB uses schema `pgvector_experiment` without Alembic/app tables.
- In Step 15.6.20, production databases migrating to canonical `pgvector` will retain all 5 required `public` tables alongside `CREATE EXTENSION vector` and `alembic_version`, so `verify_postgres_backup.py --restore` will pass cleanly once `pgvector` is part of the main schema.

---

## 6. Locale, Collation & `COLLATE "C"` Findings

- **Alpine (`musl`) vs Debian (`glibc`):** Both environments report `en_US.utf8`, yet default `ORDER BY` differs sharply: on a 29-item identifier fixture (ASCII, digits, case, punctuation, accented Unicode, combining accents, supplementary-plane emoji), Alpine `en_US.utf8` matched Python `sorted()` (`0` diffs), whereas Debian `glibc` `en_US.utf8` sorted culturally (`28 / 29` positions differed!).
- **`COLLATE "C"` Equivalence:** `ORDER BY ... COLLATE "C" ASC` matched Python `sorted()` **100%** on both Alpine and Debian across all 29 synthetic identifiers and 200 real benchmark IDs.
- **Schema Preservation:** All 16 restored `text` columns and `_pkey` index columns in `vectorforge_restore_test_09f516d6` preserved explicit `collation = C`. Restored legacy `vectors.vector_id` columns remain `collation = default` (`en_US.utf8`) until a future Alembic migration adds explicit `COLLATE "C"` or SQL queries append `COLLATE "C"`.

---

## 7. Rollback Implications & Operational Limitations

1. **Pre-Cutover `Float64` Rollback Point Preserved:** Because converting `float64` `double precision[]` to `pgvector` `float32` discards mantissa precision, retaining custom-format archives (`vf_pg_20261218T163152Z_ae13932a.dump`, `vf_pg_20261218T163220Z_9ec2dada.dump`) in protected storage provides exact `float64` restoration verified bit-for-bit across `22,008` benchmark rows.
2. **Cluster-Global Roles:** `pg_dump --format=custom` does not restore `pg_roles`; target clusters must provision `tenants`/`app`/`ops` roles (e.g., via `pg_dumpall --roles-only` or IaC provisioning) prior to `pg_restore`.
3. **Host Client Version Mismatch:** Host `PostgreSQL 18.6` binaries should not be assumed compatible with PostgreSQL 17 servers; container-pinned `PostgreSQL 17.12` client wrappers remain required.
4. **Legacy Staging API State Note:** During this rehearsal, `vectorforge-api-local-staging` was in `Exited (255)` state from an earlier workstation reboot and was intentionally left untouched per safety rules (`vectorforge-postgres`, `vectorforge-redis`, and `vectorforge-pgvector-experiment` remained healthy throughout).

---

## 8. Sanitized Manifest & Preservation

- Full sanitized manifest (counts, constraints, indexes, owners, canonical `float64` and `float32` SHA-256 checksums, tie probes): `<external-backup-root>\pgvector-dr-rehearsal-20261218\dr_rehearsal_manifest.json`.
- Target container `vectorforge-pgvector-dr-rehearsal` was stopped cleanly after verification while preserving the container, `vectorforge-pgvector-dr-data`, `vectorforge-pgvector-dr-net`, all four restored databases, archives, manifests, and SHA-256 checksums.
