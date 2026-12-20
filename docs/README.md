# VectorForge Documentation Index

All project documentation is organized below while preserving original historical paths so cross-references remain valid.

## Architecture & Numeric Contract
- [ADR-0001: PostgreSQL + pgvector Exact Search Integration](adr/ADR-0001-postgresql-exact-vector-search-integration.md)
- [Vector Float32 API Contract](vector_float32_api_contract.md)
- [Float32 Metric Compatibility & Boundary Validation](float32_metric_compatibility.md)
- [PostgreSQL Exact Vector Search Experiment](postgresql_exact_vector_search.md)
- [pgvector Integration Design](pgvector_integration_design.md)
- [pgvector Application Integration](pgvector_application_integration.md)
- [Vectorized Exact Search](vectorized_exact_search.md)

## Development & Local Environment
- [Local Development Setup Guide](development/LOCAL_SETUP.md)
- [Local Staging Setup](local_staging_setup.md)
- [pgvector Experiment Environment](pgvector_experiment_environment.md)

## Database, Reliability & Recovery
- [Database Connection Reliability](database_connection_reliability.md)
- [PostgreSQL 17 Alpine to pgvector Restore Rehearsal](postgres17_alpine_to_pgvector_restore_rehearsal.md)
- [Local Redis Recovery Drill](local_redis_recovery_drill.md)
- [End-to-End Local Recovery Rehearsal](end_to_end_local_recovery_rehearsal.md)
- [Recovery Environment Isolation](recovery_environment_isolation.md)
- [Recovery Network and Shutdown Hardening](recovery_network_and_shutdown_hardening.md)

## API, Authentication & Observability
- [API Key Authentication](api_key_authentication.md)
- [Rate Limiting](rate_limiting.md)
- [Health and Lifecycle](health_and_lifecycle.md)
- [Metrics and Observability](metrics_observability.md)

## Security & Release Qualification
- [RC3 Security and Deployment Status Summary](security/RC3_RELEASE_STATUS.md)
- [RC3 Residual HIGH CVE Owner Risk Acceptance](rc3_residual_cve_owner_risk_acceptance.md)
- [Production Security and Recovery](production_security_and_recovery.md)
- [Step 15.6.24: Vulnerability & TLS Verification](step_15_6_24_vulnerability_and_tls_verification.md)
- [Step 15.6.25: Base-Image CVE Remediation & RC2](step_15_6_25_rc2_security_remediation.md)
- [Step 15.6.26: Residual CVE Closure & RC3 Qualification](step_15_6_26_residual_cve_closure_rc3_qualification.md)
- [Step 15.6.27: Managed TLS & Release Sign-off](step_15_6_27_managed_tls_and_release_signoff.md)

## Deployment, Cutover & Operations
- [Production Deployment Guide](deployment_production.md)
- [Staging API Forensics](staging_api_forensics.md)
- [Step 15.6.20: Verification Closure](step_15_6_20_verification_closure.md)
- [Step 15.6.21: Container Build & Runtime Hardening](step_15_6_21_deployment_readiness.md)
- [Step 15.6.22: Controlled Staging & Rollback](step_15_6_22_controlled_staging_and_rollback.md)
- [Step 15.6.23: Controlled Load & Caddy TLS Rehearsal](step_15_6_23_load_tls_security_cutover.md)
- [Step 15.6.28: Managed Staging Cutover Rehearsal](step_15_6_28_managed_staging_cutover_rehearsal.md)
- [Step 15.6.29: Final Release Qualification & Cutover](step_15_6_29_final_release_qualification_and_cutover.md)

## Benchmarks
- [Benchmarks Overview](../benchmarks/README.md)
- [Step 15.6.13 Baseline Report](../benchmarks/results/vectorforge_performance_report_2026-12-15.md)
- [Step 15.6.15 Vectorized Comparison](../benchmarks/results/vectorized_exact_search_2026-12-17/vectorforge_vectorized_comparison.md)
- [Step 15.6.16B pgvector Exact Comparison](../benchmarks/results/pgvector_exact_2026-12-17/pgvector_exact_comparison.md)
