# VectorForge Production Deployment Guide

This guide describes the hardened HTTPS deployment topology for VectorForge using a non-root FastAPI container, a Caddy reverse proxy, and external managed PostgreSQL and Redis services.

> [!NOTE]
> The local development `docker-compose.yml` file is intentionally separate and remains untouched for local PostgreSQL (`127.0.0.1:5435`) and local Redis (`127.0.0.1:6380`).

## 1. Architecture Overview

```
Internet (HTTPS :443 / HTTP :80 redirect)
   │
   ▼
[Caddy Reverse Proxy]  (caddy:2.11.7-alpine, ports 80/443, auto-HTTPS + security headers)
   │  ├── Blocks public /metrics and /metrics/* (HTTP 404)
   │  └── Proxies API routes over private Docker network
   ▼
[VectorForge API]      (backend/Dockerfile, non-root UID 10001, --workers 1, expose 8010 only)
   │
   ├──► External Managed PostgreSQL (TLS: postgresql+psycopg://...?sslmode=require)
   └──► External Managed Redis      (TLS: rediss://...)
```

Key design properties:

- **No public API port:** `docker-compose.production.yml` uses `expose: ["8010"]` for `api` instead of publishing host port `8010`. External traffic enters only through Caddy on ports `80` and `443`.
- **Single-worker execution (`--workers 1`):** VectorForge uses an in-process Prometheus registry (`prometheus_client`), an async `ResourceMonitor`, and an async Redis connection pool. Running a single Uvicorn worker per container keeps metrics and lifecycle gauges coherent. Scale horizontally by adding containers behind a load balancer rather than multi-worker Uvicorn without Prometheus multiprocess aggregation.
- **Read-only root filesystem & dropped capabilities:** The `api` service runs as non-root `UID 10001` with `read_only: true`, `/tmp` mounted as `noexec,nosuid` `tmpfs`, `cap_drop: [ALL]`, and `no-new-privileges:true`.
- **Disabled OpenAPI docs in strict environments:** In `staging` and `production`, `VECTORFORGE_DOCS_ENABLED` defaults to `false`, removing `/docs`, `/redoc`, and `/openapi.json`.

## 2. Environment Configuration

Copy the sanitized production template before deploying:

```bash
cp .env.production.example .env.production
```

Populate `.env.production` with target host values (never commit `.env.production` to Git):

- `DOMAIN` and `ACME_EMAIL`: Public DNS hostname pointing to the deployment host and Let's Encrypt registration email.
- `VECTORFORGE_ENVIRONMENT=production` (or `staging`) and `VECTORFORGE_ALLOW_LOCAL_REDIS_DEFAULT=false`.
- `VECTORFORGE_ALLOWED_HOSTS`: Comma-separated list required in `staging` and `production` (wildcards `*` are rejected). Include your public domain, `api` for internal service scrapes, and `127.0.0.1,localhost` for container healthchecks.
- `VECTORFORGE_CORS_ORIGINS`: Leave empty to disable CORS for server-to-server API usage, or specify explicit `https://` origins. Wildcards (`*`) and `http://` origins are rejected in `staging` and `production`.
- `VECTORFORGE_PREAUTH_IP_HASH_SECRET`: Dedicated random secret (`>= 32` bytes) used for HMAC-SHA256 client-IP rate-limit keys.
- `VECTORFORGE_TRUSTED_PROXY_CIDRS` (also exported to Uvicorn `FORWARDED_ALLOW_IPS`): Confirmed Caddy reverse-proxy IP/CIDR on the target network (inspect actual network subnet before deploying; wildcards `*` are rejected).
- `DATABASE_URL`: PostgreSQL 17 connection URL using `postgresql+psycopg://...?sslmode=require`.
- `VECTORFORGE_REDIS_URL`: Dedicated Redis connection URL using TLS (`rediss://...`).

See [production_security_and_recovery.md](production_security_and_recovery.md) for administrative key/tenant CLI usage, pre-auth IP rate limiting, proxy allowlisting, PostgreSQL backup/restore runbooks, and Redis recovery guidance.

## 3. Pre-Deployment Database Steps

VectorForge never executes Alembic migrations automatically during application startup. Run migrations explicitly before launching or updating the API container:

```bash
# Run from backend/ with DATABASE_URL set to the target database
alembic upgrade head
```

To provision the initial tenant and API key (printed only once):

```bash
# Run from backend/ with DATABASE_URL configured
python -m scripts.bootstrap_tenant --tenant default --key-name primary
```

## 4. Reverse Proxy, TLS & Metrics Access

`docker/Caddyfile` configures Caddy with:

- Automatic HTTPS certificates stored persistently in the `caddy_data` and `caddy_config` Docker volumes.
- Automatic HTTP-to-HTTPS redirection for `{$DOMAIN}`.
- Security response headers (`Strict-Transport-Security`, `X-Content-Type-Options`, `Referrer-Policy`, `X-Frame-Options`, removal of `Server`).
- **Strict public metrics block:** `@blocked_metrics` matches `/metrics` and `/metrics/*` before `reverse_proxy api:8010` and returns `HTTP 404`.
- **Internal Prometheus scraping:** Internal monitoring agents attached to the `vectorforge_internal` network can scrape `http://api:8010/metrics` directly (make sure `api` is present in `VECTORFORGE_ALLOWED_HOSTS`).

## 5. Validation & Controlled Startup Commands

Validate the rendered Compose configuration without starting containers:

```bash
docker compose --env-file .env.production -f docker-compose.production.yml config --quiet
```

Build and verify the hardened API image:

```bash
docker compose --env-file .env.production -f docker-compose.production.yml build
```

Deploy in the target environment after DNS, firewall rules (ports `80`/`443` open; `8010`, `5432`, `6379`/`6380` closed publicly), and migrations are verified:

```bash
docker compose --env-file .env.production -f docker-compose.production.yml up -d
```

## 6. Operational Notes

- **Caddy certificate persistence:** Back up the `caddy_data` volume or avoid deleting named volumes during redeploys (`docker compose down` without `-v`) to prevent hitting ACME rate limits.
- **Health checks:** Use `/health` for container liveness and `/health/ready` for load-balancer or deployment readiness verification against both PostgreSQL and Redis.
