# RC3 Security and Deployment Status

- **Release Candidate:** `vectorforge-api:15.6.26-rc3` (`sha256:38f558affd1a3fb041aa3a6f99496eebfae446d02adb1133f6555cf022c41dfb`)
- **Qualification Verdict:** `PASS WITH GAPS`
- **Public Production Release:** **`HOLD` (Deferred / Not Deployed)**

## Verified Local Security Controls
- Trivy `v0.77.0` (DB `v2`, `2026-12-19T13:11:26Z`): `0` CRITICAL CVEs, `0` fixable CVEs across all severities, `0` Python runtime package CVEs, `0` secrets.
- Runtime minimization: `pip` and `ensurepip` removed from `/opt/venv` and `/usr/local`; non-root `10001:10001`, read-only rootfs, `cap_drop: ALL`, `no-new-privileges:true`, `512m` memory / `1.0` CPU / `128` PID limits.
- File-backed secret support (`DATABASE_URL_FILE`, `VECTORFORGE_REDIS_URL_FILE`) and local TLS fixture positive/negative tests (`sslmode=verify-full`, `rediss://` + `ssl_cert_reqs=required`) verified.

## Open Blockers Before Production Promotion
1. **15 Unfixed Upstream Debian Trixie 13.8 HIGH CVEs (`51` package findings):** All `PENDING` explicit owner risk acceptance in [../rc3_residual_cve_owner_risk_acceptance.md](../rc3_residual_cve_owner_risk_acceptance.md) (or RC4 rebuild once Debian Trixie ships security fixes).
2. **Managed PostgreSQL & Redis TLS (`NOT AVAILABLE`):** Live managed endpoints, CA bundles, and pre-production compatibility (including any future Supabase evaluation) have not been tested.
3. **Owner Release Authorization (`PENDING`):** Domain, ACME email, trusted proxy CIDRs, named Strategy B rollback owner, and explicit `GO` authorization are pending.
