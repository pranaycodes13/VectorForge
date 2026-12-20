# VectorForge Benchmarks

Reproducible performance and correctness benchmarks for VectorForge.

## Layout

- [benchmark_vector_search.py](../scripts/benchmark_vector_search.py): Isolated benchmark runner for exact brute-force search (`VectorSearchService`), NumPy `float64` correctness oracle, bounded concurrency, batch-size evaluation, and local HTTP API overhead (including actual child Uvicorn worker RSS tracking).
- [results/](results): Generated JSON, CSV, and Markdown baseline reports (duplicate-safe naming; previous runs are never overwritten).
  - Step 15.6.13 scalar baseline: [vectorforge_performance_report_2026-12-15.md](results/vectorforge_performance_report_2026-12-15.md)
  - Step 15.6.15 vectorized comparison: [vectorforge_vectorized_comparison.md](results/vectorized_exact_search_2026-12-17/vectorforge_vectorized_comparison.md)

## Safety & Isolation Model

The benchmark suite enforces strict isolation from development (`vectorforge`), test (`vectorforge_test`), staging (`vectorforge_staging`), and recovery (`vectorforge_restore_test_0898722c`) databases and Redis namespaces:

1. **PostgreSQL**: Targets only the dedicated `vectorforge_benchmark` database using the non-superuser `SELECT`-only runtime role `vectorforge_benchmark_app` for search and API traffic (configured in gitignored `.env.local-benchmark` with owner-only NTFS ACLs).
2. **Redis**: Targets dedicated logical DB `3` (`redis://127.0.0.1:6380/3`) and a unique `vfbench_*` key prefix (`VECTORFORGE_REDIS_KEY_PREFIX`). Cleanup uses `SCAN` + exact prefix verification rather than `FLUSHDB`/`FLUSHALL`. Note that a separate logical database and key prefix provide **organizational isolation, not Redis ACL security**.
3. **API Process**: When `--with-api-server` is passed, `uvicorn` binds strictly to `127.0.0.1:8015` with `--workers 1` and terminates automatically when the benchmark finishes.

## Running the Benchmark

From the repository root using the project virtual environment:

```powershell
# Standard baseline run
.\.venv\Scripts\python.exe scripts\benchmark_vector_search.py --with-api-server --start-api-port 8015 --report-date 2026-12-15

# Vectorized experiment run with batch-size evaluation
.\.venv\Scripts\python.exe scripts\benchmark_vector_search.py --with-api-server --start-api-port 8015 --batch-size-eval --experiment-dir benchmarks\results\vectorized_exact_search_2026-12-17
```

### Synthetic Workloads (Fixed Seed `20261215`)

| Scenario | Collection | Vectors | Dimension | Purpose |
|---|---|---:|---:|---|
| Tie Fixture | `bench_tie_fixture` | 8 | 16 | Deterministic `(distance, vector_id)` tie-breaking |
| A1 | `bench_a1_1k_128` | 1,000 | 128 | Vector count scaling baseline |
| A2 | `bench_a2_5k_128` | 5,000 | 128 | Vector count scaling (5x) & concurrency |
| A3 | `bench_a3_10k_128` | 10,000 | 128 | Vector count scaling (10x), Top-K, API overhead |
| B1 | `bench_b1_2k_128` | 2,000 | 128 | Dimension scaling baseline |
| B2 | `bench_b2_2k_384` | 2,000 | 384 | Dimension scaling (3x) |
| B3 | `bench_b3_2k_768` | 2,000 | 768 | Dimension scaling (6x) & concurrency |
