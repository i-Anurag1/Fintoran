# Evaluation

`evals/benchmark.py` defines benchmark cases across transactions, budgets, Financial Health Score, walk-forward forecasting, 90-day cash-cliff simulation, silent subscription leaks, market data, hybrid RAG, PDF-to-ledger reconciliation, PII masking, and adversarial isolation.

Running `python evals/run.py` executes deterministic offline verification across:
- **Deterministic numerical correctness & health score**
- **Walk-forward forecast MAPE vs. naive baseline** (`22.4%` MAPE reduction on `data/multi_month_demo.csv`)
- **Post-synthesis numeric provenance verification** (`1.0` grounded ratio; catches hallucinated figures)
- **PII redaction & reversible restoration**
- **Hybrid BM25 + Vector RRF retrieval & cross-user isolation**
- **Cross-modal document-to-ledger reconciliation** (`matched`, `unmatched`, and `potential_duplicate` links)

## Performance & Load Benchmarks

Run these reproducible benchmarks locally or in CI:
- `python scripts/benchmark_pipeline.py` — vectorized CSV ingestion throughput & SQL pushdown latency
- `python scripts/benchmark_agent.py` — fast-path single-hop bypass & TTL query cache speedup
- `scripts/load_test.py` — FastAPI concurrency test & parallel multi-provider market fan-out speedup
