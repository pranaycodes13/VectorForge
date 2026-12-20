# VectorForge API-Key Authentication

VectorForge enforces tenant isolation across all collection, vector, and search
REST endpoints using server-to-server Bearer API keys.

## Key Format & Storage

- Format: `vf_<public_id>.<secret>`
  - `public_id`: 32 lowercase hexadecimal characters (128-bit random identifier).
  - `secret`: URL-safe random token (256 bits of entropy).
- Only the SHA-256 hex digest of `<secret>` is stored in PostgreSQL (`api_keys.key_hash`).
- Plaintext keys are printed once at issuance and are never persisted or logged.

## Bootstrapping a Tenant & Key

Run from the `backend/` directory against the target `DATABASE_URL`:

```powershell
..\.venv\Scripts\python.exe -m scripts.bootstrap_tenant --tenant-name my-workspace --key-name initial-key
```

Issue an additional key for an existing tenant:

```powershell
..\.venv\Scripts\python.exe -m scripts.bootstrap_tenant --existing-tenant-name my-workspace --key-name rotation-key
```

## Authenticating HTTP Requests

Include the key in the `Authorization` header:

```text
Authorization: Bearer vf_<public_id>.<secret>
```

- Liveness and readiness probes (`GET /health`, `GET /health/ready`) remain public.
- Missing, malformed, unknown, revoked, or expired keys return `401 Unauthorized` with `WWW-Authenticate: Bearer`.
- Keys belonging to an inactive tenant (`is_active = false`) return `403 Forbidden`.
- Cross-tenant access to another tenant's collection returns `404 Not Found`.
