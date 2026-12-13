"""Concurrent FastAPI API load test & sequential vs parallel market fan-out benchmark."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor

import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fastapi.testclient import TestClient

from api.main import app
from database import db
from providers import market as market_provider
from providers.cache import provider_cache
from services.import_pipeline import commit_preview, validate_and_preview


def _benchmark_market_fanout(delay_s: float = 0.04) -> dict:
    """Measure sequential provider calls vs concurrent fetch_research_bundle + cache."""
    import tools.market_tools as mt
    import providers.fred as fred_mod

    class _FakeTicker:
        def __init__(self, _t):
            self.fast_info = {"lastPrice": 195.0, "previousClose": 192.0, "dayHigh": 197.0, "dayLow": 191.0, "currency": "USD"}
            self.recommendations = None

        def history(self, period="1y"):
            time.sleep(delay_s)
            return pd.DataFrame({"Date": ["2026-01-01", "2026-01-02"], "Close": [190.0, 195.0], "Volume": [1000, 1100]})

        @property
        def info(self):
            time.sleep(delay_s)
            return {"longName": "Apple Inc.", "sector": "Technology", "marketCap": 3_000_000_000_000}

    orig_yf = sys.modules.get("yfinance")
    orig_news = mt.search_financial_news
    orig_price = mt.get_stock_price
    orig_rec = mt.get_analyst_recommendations
    orig_fred = fred_mod.series_observations

    sys.modules["yfinance"] = type("FakeYF", (), {"Ticker": _FakeTicker})()
    mt.get_stock_price = lambda t: (time.sleep(delay_s) or {"status": "ok", "ticker": t, "current_price": 195.0, "currency": "USD"})
    mt.get_analyst_recommendations = lambda t: (time.sleep(delay_s) or {"status": "ok", "ticker": t, "recommendations": "Buy"})
    mt.search_financial_news = lambda q, max_results=5: (time.sleep(delay_s) or {"status": "ok", "results": [{"title": "News"}]})
    fred_mod.series_observations = lambda s, limit=100: (time.sleep(delay_s) or {"status": "ok", "data": {"observations": []}})

    try:
        provider_cache.clear()
        t0 = time.perf_counter()
        market_provider.quote("AAPL", use_cache=False)
        market_provider.history("AAPL", "1y", use_cache=False)
        market_provider.fundamentals("AAPL", use_cache=False)
        mt.get_analyst_recommendations("AAPL")
        mt.search_financial_news("AAPL")
        fred_mod.series_observations("CPIAUCSL")
        seq_ms = (time.perf_counter() - t0) * 1000.0

        provider_cache.clear()
        t1 = time.perf_counter()
        market_provider.fetch_research_bundle("AAPL", "1y", "CPIAUCSL")
        par_cold_ms = (time.perf_counter() - t1) * 1000.0

        t2 = time.perf_counter()
        market_provider.fetch_research_bundle("AAPL", "1y", "CPIAUCSL")
        par_warm_ms = (time.perf_counter() - t2) * 1000.0

        return {
            "sequential_ms": round(seq_ms, 2),
            "parallel_cold_ms": round(par_cold_ms, 2),
            "parallel_warm_cache_ms": round(par_warm_ms, 2),
            "parallel_speedup_pct": round(((seq_ms - par_cold_ms) / seq_ms) * 100.0, 1),
        }
    finally:
        if orig_yf is not None:
            sys.modules["yfinance"] = orig_yf
        else:
            sys.modules.pop("yfinance", None)
        mt.search_financial_news = orig_news
        mt.get_stock_price = orig_price
        mt.get_analyst_recommendations = orig_rec
        fred_mod.series_observations = orig_fred
        provider_cache.clear()


def run_load_test(total_requests: int = 120, workers: int = 8) -> dict:
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    demo_csv = os.path.join(root, "data", "multi_month_demo.csv")

    with tempfile.TemporaryDirectory() as tmp:
        old_db = db.DB_PATH
        db.DB_PATH = os.path.join(tmp, "load.db")
        try:
            db.init_db()
            client = TestClient(app)
            signup = client.post("/api/v1/auth/signup", json={"username": "load_user", "password": "strongpassword1"})
            assert signup.status_code == 200
            body = signup.json()
            token = body["token"]
            uid = body["user"]["id"]

            with open(demo_csv, "rb") as fh:
                prev = validate_and_preview(uid, "multi_month_demo.csv", fh.read())
            commit_preview(uid, prev)

            headers = {"Authorization": f"Bearer {token}"}
            endpoints = [
                "/healthz",
                "/api/v1/transactions?limit=25&offset=0",
                "/api/v1/analytics/overview",
                "/api/v1/analytics/cash-cliff?days=60",
            ]

            latencies = []
            errors = 0

            def _hit(idx: int):
                ep = endpoints[idx % len(endpoints)]
                t0 = time.perf_counter()
                r = client.get(ep, headers=headers)
                return r.status_code, (time.perf_counter() - t0) * 1000.0

            t_start = time.perf_counter()
            with ThreadPoolExecutor(max_workers=workers) as pool:
                for code, ms in pool.map(_hit, range(total_requests)):
                    latencies.append(ms)
                    if code >= 400:
                        errors += 1
            total_s = time.perf_counter() - t_start

            latencies.sort()
            p50 = latencies[len(latencies) // 2]
            p95 = latencies[int(0.95 * (len(latencies) - 1))]
            fanout = _benchmark_market_fanout()

            return {
                "total_requests": total_requests,
                "concurrency": workers,
                "rps": round(total_requests / max(total_s, 0.001), 1),
                "p50_ms": round(p50, 2),
                "p95_ms": round(p95, 2),
                "error_rate_pct": round((errors / total_requests) * 100.0, 2),
                "market_fanout": fanout,
            }
        finally:
            db.DB_PATH = old_db


if __name__ == "__main__":
    print(json.dumps(run_load_test(), indent=2))
