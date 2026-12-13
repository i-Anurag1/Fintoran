import types
import sys
import pandas as pd

from providers import fred, market, resilience, sec_edgar


def test_retry_call_succeeds_after_transient_error():
    calls = {"n": 0}

    def flaky():
        calls["n"] += 1
        if calls["n"] < 2:
            raise RuntimeError("transient")
        return "ok"

    assert resilience.retry_call(flaky, attempts=3, base_delay=0.0) == "ok"
    assert calls["n"] == 2


def test_sec_edgar_handles_missing_user_agent_and_invalid_cik(monkeypatch):
    monkeypatch.delenv("SEC_USER_AGENT", raising=False)
    res = sec_edgar.submissions("0000320193")
    assert res["status"] == "unavailable"
    assert "SEC_USER_AGENT" in res["reason"]

    monkeypatch.setenv("SEC_USER_AGENT", "FintoranTest/1.0 test@example.com")
    bad = sec_edgar.company_facts("AAPL")
    assert bad["status"] == "unavailable"


def test_fred_handles_missing_key(monkeypatch):
    monkeypatch.delenv("FRED_API_KEY", raising=False)
    res = fred.series_observations("CPIAUCSL")
    assert res["status"] == "unavailable"


def test_market_history_and_risk_empty_ticker(monkeypatch):
    class EmptyTicker:
        def history(self, period="1y"):
            return pd.DataFrame()

        @property
        def info(self):
            return {}

    fake_yf = types.SimpleNamespace(Ticker=lambda t: EmptyTicker())
    monkeypatch.setitem(sys.modules, "yfinance", fake_yf)

    h = market.history("INVALID")
    assert h["status"] == "unavailable"
    r = market.returns_volatility_drawdown("INVALID")
    assert r["status"] == "unavailable"
    f = market.fundamentals("INVALID")
    assert f["status"] == "unavailable"
