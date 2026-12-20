# VectorForge Local Development Setup

## Prerequisites
- Python `3.13`
- Docker Desktop (or local PostgreSQL `17` + `pgvector 1.0.0` and Redis `7`)

## Setup Steps

1. **Create and activate a virtual environment:**
   ```powershell
   py -3.13 -m venv .venv
   .\.venv\Scripts\Activate.ps1
   pip install -r requirements.txt
   ```

2. **Start PostgreSQL 17 with `pgvector 1.0.0` and Redis 7:**
   > Note: `docker-compose.yml` starts `postgres:17-alpine` (legacy baseline without `pgvector`). For the current `7f3c2a9b41e0` schema, run PostgreSQL 17 with `pgvector 1.0.0`:
   ```powershell
   docker run -d --name vectorforge-pgvector-dev `
     -p 127.0.0.1:5435:5432 `
     -e POSTGRES_USER=vectorforge `
     -e POSTGRES_PASSWORD=change_me `
     -e POSTGRES_DB=vectorforge `
     pgvector/pgvector:1.0.0-pg17@sha256:5b07d56d9dff59b4dcfa6bb385f1870c9c4a2f30389bab4444e8d361e0739061
   docker compose up -d vectorforge-redis
   ```

3. **Create `.env` from `.env.example`:**
   ```powershell
   Copy-Item .env.example .env
   ```
   Update placeholder passwords in `.env` for your local workstation only (never commit `.env`).

4. **Run Alembic migrations & create a local API key:**
   ```powershell
   cd backend
   ..\.venv\Scripts\python.exe -m alembic upgrade head
   ..\.venv\Scripts\python.exe -m scripts.bootstrap_tenant --tenant-name local-dev --key-name dev-key
   ```

5. **Run unit tests and start the server:**
   ```powershell
   ..\.venv\Scripts\python.exe -m ruff check .
   ..\.venv\Scripts\python.exe -m pytest tests/unit -q
   ..\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8010
   ```

6. **Verify health endpoints:**
   - `GET http://127.0.0.1:8010/health` -> `{"status":"ok","service":"vectorforge"}`
   - `GET http://127.0.0.1:8010/health/ready` -> `{"status":"ready","checks":{"postgres":"ok","redis":"ok"}}`
