# Testing

## Local validation

1. Install dependencies: `pip install -r requirements.txt`
2. Run full test suite: `pytest -q` (82 unit, integration, API, security, RAG, memory, and Streamlit `AppTest` UI tests)
3. Run compile check: `python -m compileall -q .`
4. Run smoke test: `python scripts/smoke_test.py`
5. Run deterministic evaluation suite: `python evals/run.py`
6. Run performance & load benchmarks:
   - `python scripts/benchmark_pipeline.py`
   - `python scripts/benchmark_agent.py`
   - `python scripts/load_test.py`
7. Start Streamlit UI: `streamlit run app.py`
8. Start FastAPI REST/SSE service (optional): `uvicorn api.main:app --reload`

## CI

GitHub Actions installs dependencies on Python 3.11 and 3.12, runs compile checks, `pytest -q`, smoke tests, the release audit, `evals/run.py`, all three benchmark/load scripts, and builds + health-checks the multi-stage Docker image.
