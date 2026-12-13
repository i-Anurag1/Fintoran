import altair as alt
import pandas as pd
import streamlit as st

from database import db
from providers.market import fetch_research_bundle, quote
from ui.context import balance, current_user, fmt_money, page_header


def _render_portfolio_tab(u: dict):
    st.caption("Track equity/ETF positions alongside your cash surplus and evaluate concentration.")
    with st.form("holding_form", clear_on_submit=True):
        c1, c2, c3, c4 = st.columns([1.2, 1, 1, 1.8])
        with c1:
            ticker = st.text_input("Ticker", placeholder="AAPL / TCS.NS").strip().upper()
        with c2:
            shares = st.number_input("Shares", min_value=0.01, value=1.0, step=1.0)
        with c3:
            avg_cost = st.number_input("Avg Cost", min_value=0.0, value=100.0, step=10.0)
        with c4:
            notes = st.text_input("Notes", placeholder="Core holding")
        if st.form_submit_button("Save position", type="primary"):
            if ticker:
                db.upsert_holding(u["id"], ticker, shares, avg_cost, notes)
                db.log_audit(u["id"], "holding_upserted", "holding", ticker, {"shares": shares, "avg_cost": avg_cost})
                st.success(f"Saved {ticker}.")
                st.rerun()

    holdings = db.list_holdings(u["id"])
    if not holdings:
        st.info("No portfolio holdings recorded yet. Add a ticker above or use the Research Terminal tab.")
        return

    fetch_live = st.checkbox("Fetch live quotes for portfolio valuation", value=False)
    enriched = []
    total_cost = 0.0
    total_value = 0.0
    for h in holdings:
        cost_basis = float(h["shares"]) * float(h["avg_cost"])
        total_cost += cost_basis
        live_price = None
        if fetch_live:
            q = quote(h["ticker"])
            if q.get("status") == "ok":
                live_price = float(q["data"]["current_price"])
        mkt_val = float(h["shares"]) * live_price if live_price is not None else cost_basis
        total_value += mkt_val
        pnl = mkt_val - cost_basis
        enriched.append(
            {
                "Ticker": h["ticker"],
                "Shares": h["shares"],
                "Avg Cost": round(h["avg_cost"], 2),
                "Live Price": round(live_price, 2) if live_price is not None else "—",
                "Market Value": round(mkt_val, 2),
                "Unrealized P&L": round(pnl, 2) if live_price is not None else "—",
                "Notes": h.get("notes") or "",
            }
        )

    m1, m2, m3 = st.columns(3)
    m1.metric("Cost Basis", f"{total_cost:,.2f}")
    m2.metric("Portfolio Value", f"{total_value:,.2f}")
    m3.metric("Cash Available", fmt_money(balance()))
    st.dataframe(enriched, use_container_width=True, hide_index=True)

    del_t = st.selectbox("Remove position", [h["ticker"] for h in holdings])
    if st.button("Delete holding"):
        db.delete_holding(u["id"], del_t)
        st.success(f"Removed {del_t}.")
        st.rerun()


def _render_research_tab():
    st.caption(
        "Informational research only. Fetches Yahoo Finance, SEC EDGAR, FRED, and News concurrently with TTL caching."
    )
    c1, c2, c3 = st.columns([2, 1, 1.5])
    with c1:
        ticker = st.text_input("Ticker or numeric SEC CIK", value="AAPL").strip().upper()
    with c2:
        period = st.selectbox("Historical window", ["3mo", "6mo", "1y", "2y", "5y"], index=2)
    with c3:
        fred_series = st.text_input("FRED series ID", value="CPIAUCSL", key="fred_series").strip().upper()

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

    with st.spinner("Running parallel market & macro lookup..."):
        bundle = fetch_research_bundle(active["ticker"], active["period"], fred_series or active["fred_series"])

    q = bundle["quote"]
    st.subheader("Live Quote")
    if q.get("status") == "ok":
        d = q["data"]
        ccy = d.get("currency", "USD")
        m1, m2, m3, m4 = st.columns(4)
        m1.metric("Current Price", f"{d.get('current_price')} {ccy}")
        m2.metric("Previous Close", f"{d.get('previous_close')} {ccy}")
        m3.metric("Day High", f"{d.get('day_high')} {ccy}")
        m4.metric("Day Low", f"{d.get('day_low')} {ccy}")
    else:
        st.info(q.get("data", {}).get("error", f"Quote unavailable for {active['ticker']}."))

    if q.get("provenance"):
        st.caption(f"Data as of {q['provenance'].get('retrieved_at')} · {q['provenance'].get('provider')}")

    st.subheader("Price History & Quantitative Risk")
    h = bundle["history"]
    if h.get("status") == "ok" and h.get("data"):
        hist_df = pd.DataFrame(h["data"])
        if "Date" in hist_df and "Close" in hist_df:
            chart = (
                alt.Chart(hist_df)
                .mark_area(
                    line={"color": "#2563EB"},
                    color=alt.Gradient(
                        gradient="linear",
                        stops=[alt.GradientStop(color="#DBEAFE", offset=0), alt.GradientStop(color="rgba(255,255,255,0)", offset=1)],
                        x1=1, x2=1, y1=1, y2=0,
                    ),
                )
                .encode(
                    x=alt.X("Date:T", title="Date"),
                    y=alt.Y("Close:Q", title="Close", scale=alt.Scale(zero=False)),
                    tooltip=["Date:T", alt.Tooltip("Close:Q", format=",.2f")],
                )
                .properties(height=280)
            )
            st.altair_chart(chart, use_container_width=True)
    else:
        st.info(h.get("error", "Historical data unavailable."))

    risk = bundle["risk"]
    if risk.get("status") == "ok":
        rd = risk["data"]
        r1, r2, r3, r4 = st.columns(4)
        r1.metric("Period Return", f"{rd.get('period_return_pct', 0.0):.2f}%")
        r2.metric("Annualized Volatility", f"{rd.get('annualized_volatility_pct', 0.0):.2f}%")
        r3.metric("Max Drawdown", f"{rd.get('max_drawdown_pct', 0.0):.2f}%")
        ma20 = rd.get("moving_average_20")
        r4.metric("20D Moving Avg", f"{ma20:.2f}" if ma20 is not None else "N/A")

    col_f, col_a = st.columns(2)
    with col_f:
        st.subheader("Company Fundamentals")
        fund = bundle["fundamentals"]
        if fund.get("status") == "ok" and fund.get("data"):
            st.dataframe([{"Metric": k, "Value": v} for k, v in fund["data"].items()], use_container_width=True, hide_index=True)
        else:
            st.info(fund.get("error", "Fundamentals unavailable."))
    with col_a:
        st.subheader("Analyst Recommendations")
        rec = bundle["recommendations"]
        if rec.get("status") == "ok" and "latest_recommendation_counts" in rec:
            st.dataframe([{"Rating": k, "Count": v} for k, v in rec["latest_recommendation_counts"].items()], use_container_width=True, hide_index=True)
        else:
            st.info(rec.get("recommendations") or rec.get("error", "Analyst data unavailable."))

    if active["ticker"].isdigit():
        st.subheader("SEC EDGAR Filings")
        sub = bundle["sec_submissions"]
        if sub and sub.get("status") == "ok":
            st.json(sub)
        else:
            st.info((sub or {}).get("reason", "SEC submissions unavailable."))

    st.subheader("Macro Context (FRED)")
    fred_res = bundle.get("fred")
    if fred_res and fred_res.get("status") == "ok":
        obs = (fred_res.get("data") or {}).get("observations", [])
        if obs:
            obs_df = pd.DataFrame(obs)
            obs_df["value_num"] = pd.to_numeric(obs_df["value"], errors="coerce")
            clean_obs = obs_df.dropna(subset=["value_num"])
            if not clean_obs.empty:
                m_chart = (
                    alt.Chart(clean_obs.tail(60))
                    .mark_line(color="#059669")
                    .encode(
                        x=alt.X("date:T", title="Date"),
                        y=alt.Y("value_num:Q", title=fred_series or active["fred_series"], scale=alt.Scale(zero=False)),
                        tooltip=["date:T", "value_num:Q"],
                    )
                    .properties(height=220)
                )
                st.altair_chart(m_chart, use_container_width=True)
    else:
        st.info((fred_res or {}).get("reason", "FRED data unavailable (configure FRED_API_KEY to enable)."))

    st.subheader("Financial News")
    news = bundle["news"]
    if news.get("status") == "ok" and news.get("results"):
        for item in news["results"]:
            with st.container(border=True):
                title = item.get("title") or "Untitled"
                url = item.get("url")
                st.markdown(f"**[{title}]({url})**" if url else f"**{title}**")
                st.caption(f"{item.get('source') or 'Source'} · {item.get('date') or ''}")
                if item.get("excerpt"):
                    st.write(item["excerpt"])
    else:
        st.info(news.get("error", "Financial news unavailable."))


def render():
    page_header("Investments & Macro", "Portfolio tracker and parallel market, SEC EDGAR, and FRED intelligence.")
    u = current_user()
    t1, t2 = st.tabs(["Research Terminal", "Portfolio & Watchlist"])
    with t1:
        _render_research_tab()
    with t2:
        _render_portfolio_tab(u)


render()
