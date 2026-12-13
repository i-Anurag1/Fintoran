"""Market data adapters with TTL caching and concurrent multi-provider fan-out."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from providers.cache import provider_cache
from providers.fred import series_observations
from providers.sec_edgar import company_facts, submissions
from tools import market_tools


def _provenance(provider, source, dataset_date_range=None, freshness="provider-dependent"):
    result = {
        "provider": provider,
        "source": source,
        "retrieved_at": datetime.now(timezone.utc).isoformat(),
        "freshness": freshness,
    }
    if dataset_date_range:
        result["dataset_date_range"] = dataset_date_range
    return result


def quote(ticker, *, use_cache: bool = True):
    t = (ticker or "").strip().upper()
    if not t:
        return {"status": "unavailable", "data": {"error": "Ticker is required."}, "provenance": None}

    def _load():
        data = market_tools.get_stock_price(t)
        if data.get("status") != "ok":
            return {"status": "unavailable", "data": data, "provenance": data.get("provenance")}
        return {"status": "ok", "data": data, "provenance": data.get("provenance") or _provenance("yfinance", "Yahoo Finance via yfinance")}

    return provider_cache.get_or_set(f"quote:{t}", _load, ttl_seconds=180) if use_cache else _load()


def history(ticker, period="1y", *, use_cache: bool = True):
    t = (ticker or "").strip().upper()
    if not t:
        return {"status": "unavailable", "data": [], "error": "Ticker is required.", "provenance": None}

    def _load():
        try:
            import yfinance as yf
            from providers.resilience import retry_call

            frame = retry_call(lambda: yf.Ticker(t).history(period=period))
            if frame is None or frame.empty:
                return {"status": "unavailable", "data": [], "error": f"No historical price data found for {t}.", "provenance": None}
            return {
                "status": "ok",
                "data": frame.reset_index().to_dict("records"),
                "provenance": _provenance("yfinance", "Yahoo Finance via yfinance", period),
            }
        except Exception:
            return {"status": "unavailable", "data": [], "error": "Market history unavailable right now.", "provenance": None}

    return provider_cache.get_or_set(f"history:{t}:{period}", _load, ttl_seconds=300) if use_cache else _load()


def fundamentals(ticker, *, use_cache: bool = True):
    t = (ticker or "").strip().upper()
    if not t:
        return {"status": "unavailable", "ticker": t, "data": {}, "error": "Ticker is required.", "provenance": None}

    def _load():
        try:
            import yfinance as yf
            from providers.resilience import retry_call

            info = retry_call(lambda: yf.Ticker(t).info) or {}
            fields = {
                key: info.get(key)
                for key in (
                    "longName", "sector", "industry", "marketCap", "enterpriseValue",
                    "trailingPE", "forwardPE", "profitMargins", "operatingMargins",
                    "returnOnEquity", "totalRevenue", "operatingIncome", "freeCashflow",
                    "totalCash", "totalDebt",
                )
                if info.get(key) is not None
            }
            if not fields:
                return {"status": "unavailable", "ticker": t, "data": {}, "error": f"No fundamentals found for {t}.", "provenance": None}
            return {"status": "ok", "ticker": t, "data": fields, "provenance": _provenance("yfinance", "Yahoo Finance via yfinance")}
        except Exception:
            return {"status": "unavailable", "ticker": t, "data": {}, "error": "Company fundamentals are unavailable right now.", "provenance": None}

    return provider_cache.get_or_set(f"fundamentals:{t}", _load, ttl_seconds=600) if use_cache else _load()


def returns_volatility_drawdown(ticker, period="1y", *, use_cache: bool = True):
    result = history(ticker, period, use_cache=use_cache)
    if result.get("status") != "ok":
        return result
    try:
        import pandas as pd

        frame = pd.DataFrame(result["data"])
        close_col = "Close"
        if close_col not in frame or frame.empty:
            return {"status": "unavailable", "ticker": ticker, "data": {}, "error": "No closing price data available.", "provenance": None}
        frame[close_col] = pd.to_numeric(frame[close_col], errors="coerce")
        frame = frame.dropna(subset=[close_col])
        if frame.empty:
            return {"status": "unavailable", "ticker": ticker, "data": {}, "error": "No numeric closing price data available.", "provenance": None}
        returns = frame[close_col].pct_change().dropna()
        running_max = frame[close_col].cummax()
        drawdown = frame[close_col] / running_max - 1
        return {
            "status": "ok",
            "ticker": ticker,
            "data": {
                "period_return_pct": float((frame[close_col].iloc[-1] / frame[close_col].iloc[0] - 1) * 100) if len(frame) > 1 else 0.0,
                "annualized_volatility_pct": float(returns.std(ddof=1) * (252 ** 0.5) * 100) if len(returns) > 1 else 0.0,
                "max_drawdown_pct": float(drawdown.min() * 100) if len(drawdown) else 0.0,
                "moving_average_20": float(frame[close_col].rolling(20).mean().iloc[-1]) if len(frame) >= 20 else None,
                "moving_average_50": float(frame[close_col].rolling(50).mean().iloc[-1]) if len(frame) >= 50 else None,
                "volume_latest": float(pd.to_numeric(frame.get("Volume"), errors="coerce").iloc[-1]) if "Volume" in frame and len(frame) else None,
            },
            "provenance": result.get("provenance"),
        }
    except Exception:
        return {"status": "unavailable", "ticker": ticker, "data": {}, "error": "Market analytics are unavailable right now.", "provenance": None}


def fetch_research_bundle(ticker: str, period: str = "1y", fred_series: str = "CPIAUCSL") -> dict:
    """Concurrently fetch quote, history/risk, fundamentals, analyst ratings, SEC, FRED, and news."""
    t = (ticker or "").strip().upper()
    f_id = (fred_series or "").strip().upper()

    with ThreadPoolExecutor(max_workers=6) as pool:
        fut_quote = pool.submit(quote, t)
        fut_hist = pool.submit(history, t, period)
        fut_fund = pool.submit(fundamentals, t)
        fut_rec = pool.submit(lambda: provider_cache.get_or_set(f"rec:{t}", lambda: market_tools.get_analyst_recommendations(t), ttl_seconds=600))
        fut_news = pool.submit(lambda: provider_cache.get_or_set(f"news:{t}", lambda: market_tools.search_financial_news(t), ttl_seconds=300))
        fut_fred = pool.submit(lambda: provider_cache.get_or_set(f"fred:{f_id}", lambda: series_observations(f_id), ttl_seconds=900)) if f_id else None
        fut_sec_sub = pool.submit(lambda: provider_cache.get_or_set(f"sec_sub:{t}", lambda: submissions(t), ttl_seconds=600)) if t.isdigit() else None
        fut_sec_facts = pool.submit(lambda: provider_cache.get_or_set(f"sec_facts:{t}", lambda: company_facts(t), ttl_seconds=600)) if t.isdigit() else None

        hist_res = fut_hist.result()
        risk_res = returns_volatility_drawdown(t, period, use_cache=True) if hist_res.get("status") == "ok" else hist_res
        return {
            "ticker": t,
            "period": period,
            "quote": fut_quote.result(),
            "history": hist_res,
            "risk": risk_res,
            "fundamentals": fut_fund.result(),
            "recommendations": fut_rec.result(),
            "news": fut_news.result(),
            "fred": fut_fred.result() if fut_fred else None,
            "sec_submissions": fut_sec_sub.result() if fut_sec_sub else None,
            "sec_facts": fut_sec_facts.result() if fut_sec_facts else None,
        }
