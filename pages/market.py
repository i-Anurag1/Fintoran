import pandas as pd
import streamlit as st

from providers.fred import series_observations
from providers.market import fundamentals, history, quote, returns_volatility_drawdown
from providers.sec_edgar import company_facts, submissions
from tools.market_tools import get_analyst_recommendations, search_financial_news
from ui.context import page_header


@st.cache_data(ttl=300, show_spinner=False)
def _cached_quote(ticker: str) -> dict:
    return quote(ticker)


@st.cache_data(ttl=300, show_spinner=False)
def _cached_history(ticker: str, period: str) -> dict:
    return history(ticker, period)


@st.cache_data(ttl=300, show_spinner=False)
def _cached_risk(ticker: str, period: str) -> dict:
    return returns_volatility_drawdown(ticker, period)


@st.cache_data(ttl=600, show_spinner=False)
def _cached_fundamentals(ticker: str) -> dict:
    return fundamentals(ticker)


@st.cache_data(ttl=600, show_spinner=False)
def _cached_recommendations(ticker: str) -> dict:
    return get_analyst_recommendations(ticker)


@st.cache_data(ttl=600, show_spinner=False)
def _cached_sec_submissions(cik: str) -> dict:
    return submissions(cik)


@st.cache_data(ttl=600, show_spinner=False)
def _cached_sec_facts(cik: str) -> dict:
    return company_facts(cik)


@st.cache_data(ttl=900, show_spinner=False)
def _cached_fred(series_id: str) -> dict:
    return series_observations(series_id)


@st.cache_data(ttl=300, show_spinner=False)
def _cached_news(query: str) -> dict:
    return search_financial_news(query)


def render():
    page_header(
        "Market Research",
        "Quotes, history, fundamentals, filings, macro context, news, and source provenance.",
    )
    st.caption(
        "Informational research only. External data is provider-dependent and shown with freshness metadata."
    )

    c1, c2, c3 = st.columns([2, 1, 1.5])
    with c1:
        ticker = st.text_input("Ticker or numeric SEC CIK", value="AAPL").strip().upper()
    with c2:
        period = st.selectbox("Historical window", ["3mo", "6mo", "1y", "2y", "5y"], index=2)
    with c3:
        fred_series = st.text_input("Optional FRED series ID", value="CPIAUCSL", key="fred_series").strip().upper()

    if st.button("Research", type="primary"):
        st.session_state["market_active_query"] = {
            "ticker": ticker,
            "period": period,
            "fred_series": fred_series,
        }

    active = st.session_state.get("market_active_query")
    if not active:
        st.info("Enter a ticker symbol (e.g. `AAPL`, `TCS.NS`) or numeric CIK and click **Research**.")
        return

    q_ticker = active["ticker"]
    q_period = active["period"]
    q_fred = fred_series or active["fred_series"]

    # Quote
    q = _cached_quote(q_ticker)
    st.subheader("Quote")
    if q.get("status") == "ok":
        d = q["data"]
        ccy = d.get("currency", "USD")
        m1, m2, m3, m4 = st.columns(4)
        m1.metric("Current Price", f"{d.get('current_price')} {ccy}")
        m2.metric("Previous Close", f"{d.get('previous_close')} {ccy}")
        m3.metric("Day High", f"{d.get('day_high')} {ccy}")
        m4.metric("Day Low", f"{d.get('day_low')} {ccy}")
    else:
        st.info(q.get("data", {}).get("error", f"Quote unavailable for {q_ticker}."))
    if q.get("provenance"):
        st.caption(f"Data as of {q['provenance'].get('retrieved_at')} · {q['provenance'].get('provider')}")

    # Historical price & risk
    st.subheader("Historical price and risk")
    h = _cached_history(q_ticker, q_period)
    if h.get("status") == "ok" and h.get("data"):
        hist_df = pd.DataFrame(h["data"])
        if "Date" in hist_df and "Close" in hist_df:
            st.line_chart(hist_df.set_index("Date")[["Close"]])
        with st.expander("Raw price history table"):
            st.dataframe(hist_df, use_container_width=True, hide_index=True)
    else:
        st.info(h.get("error", "Historical data unavailable."))

    risk = _cached_risk(q_ticker, q_period)
    if risk.get("status") == "ok":
        rd = risk["data"]
        r1, r2, r3, r4 = st.columns(4)
        r1.metric("Period Return", f"{rd.get('period_return_pct', 0.0):.2f}%")
        r2.metric("Annualized Volatility", f"{rd.get('annualized_volatility_pct', 0.0):.2f}%")
        r3.metric("Max Drawdown", f"{rd.get('max_drawdown_pct', 0.0):.2f}%")
        ma20 = rd.get("moving_average_20")
        r4.metric("20D Moving Avg", f"{ma20:.2f}" if ma20 is not None else "N/A")
    else:
        st.info(risk.get("error", "Risk metrics unavailable."))

    # Company fundamentals & analyst data
    col_f, col_a = st.columns(2)
    with col_f:
        st.subheader("Company fundamentals")
        fund = _cached_fundamentals(q_ticker)
        if fund.get("status") == "ok" and fund.get("data"):
            fund_rows = [{"Metric": k, "Value": v} for k, v in fund["data"].items()]
            st.dataframe(fund_rows, use_container_width=True, hide_index=True)
        else:
            st.info(fund.get("error", "Fundamentals unavailable."))

    with col_a:
        st.subheader("Analyst data")
        rec = _cached_recommendations(q_ticker)
        if rec.get("status") == "ok":
            if "latest_recommendation_counts" in rec:
                rec_rows = [{"Rating": k, "Count": v} for k, v in rec["latest_recommendation_counts"].items()]
                st.dataframe(rec_rows, use_container_width=True, hide_index=True)
            else:
                st.info(rec.get("recommendations", "No analyst data available."))
        else:
            st.info(rec.get("error", "Analyst data unavailable."))

    # SEC EDGAR
    st.subheader("SEC filing data")
    if q_ticker.isdigit():
        sub = _cached_sec_submissions(q_ticker)
        if sub.get("status") == "ok":
            st.json(sub)
        else:
            st.info(sub.get("reason", "SEC submissions unavailable."))
        facts = _cached_sec_facts(q_ticker)
        if facts.get("status") == "ok":
            with st.expander("SEC XBRL Company Facts"):
                st.json(facts)
        else:
            st.info(facts.get("reason", "SEC company facts unavailable."))
    else:
        st.info("SEC adapter expects a numeric CIK (for example `0000320193` for Apple) for filing retrieval.")

    # FRED Macro
    st.subheader("Macro context")
    if q_fred:
        fred_res = _cached_fred(q_fred)
        if fred_res.get("status") == "ok":
            obs = (fred_res.get("data") or {}).get("observations", [])
            if obs:
                obs_df = pd.DataFrame(obs)
                st.dataframe(obs_df.tail(25), use_container_width=True, hide_index=True)
            else:
                st.json(fred_res)
            if fred_res.get("provenance"):
                st.caption(f"FRED retrieved at {fred_res['provenance'].get('retrieved_at')}")
        else:
            st.info(fred_res.get("reason", "FRED data unavailable."))

    # Financial news
    st.subheader("Financial news")
    news_res = _cached_news(q_ticker)
    if news_res.get("status") == "ok" and news_res.get("results"):
        for item in news_res["results"]:
            with st.container(border=True):
                title = item.get("title") or "Untitled"
                url = item.get("url")
                if url:
                    st.markdown(f"**[{title}]({url})**")
                else:
                    st.markdown(f"**{title}**")
                st.caption(f"{item.get('source') or 'Source'} · {item.get('date') or ''}")
                if item.get("excerpt"):
                    st.write(item["excerpt"])
    else:
        st.info(news_res.get("error", "No financial news results available."))


render()
