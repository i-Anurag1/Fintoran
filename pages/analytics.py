import pandas as pd
import streamlit as st

from analytics.financial import (
    anomaly_explanations,
    category_trends,
    income_vs_expense,
    merchant_concentration,
    percentile_outliers,
    rolling_spending_average,
    scenario,
    seasonal_spending_patterns,
    spending_trend,
)
from analytics.forecast import compare
from ui.context import balance, fmt_money, page_header, transactions


def render():
    page_header("Analytics", "Deterministic trends, outliers, forecasts, and scenarios.")
    tx = transactions()
    if not tx:
        st.info("Load transactions first.")
        return

    frequency = st.selectbox("Spending trend granularity", ["D", "W", "M"], index=2)
    trend_df = spending_trend(tx, frequency)
    st.subheader("Spending trend")
    if not trend_df.empty:
        st.line_chart(trend_df.set_index("period"))
    else:
        st.info("No expense transactions available for spending trends.")

    c1, c2 = st.columns(2)
    with c1:
        st.subheader("Merchant concentration")
        mc = merchant_concentration(tx)
        st.metric("Top merchants share", f"{mc['top_n_share_pct']:.1f}%")
        if mc["merchants"]:
            mc_df = pd.DataFrame(
                [{"Merchant": k, "Spending": v} for k, v in mc["merchants"].items()]
            )
            st.dataframe(mc_df, use_container_width=True, hide_index=True)
        else:
            st.info("No merchant spending data available.")

    with c2:
        st.subheader("Forecast models")
        fc = compare(tx)
        models = fc.get("models", {})
        m1, m2, m3 = st.columns(3)
        m1.metric("Naive", fmt_money(models.get("naive", 0.0)))
        m2.metric("Moving Avg", fmt_money(models.get("moving_average", 0.0)))
        m3.metric("Weighted MA", fmt_money(models.get("weighted_moving_average", 0.0)))
        st.caption(f"Selected model: **{fc.get('selected')}** · Holdout evaluated: `{fc.get('holdout_evaluated')}`")
        if fc.get("holdout_evaluated") and fc.get("holdout_errors"):
            err_rows = [{"Model": k, "Abs Holdout Error": round(v, 2)} for k, v in fc["holdout_errors"].items()]
            st.dataframe(err_rows, use_container_width=True, hide_index=True)
        st.caption(fc.get("limitation", ""))

    st.subheader("Income vs expense / cash flow")
    ive = income_vs_expense(tx)
    if not ive.empty:
        st.dataframe(ive, use_container_width=True, hide_index=True)
    else:
        st.info("No cash-flow periods available.")

    st.subheader("Category trend")
    ct = category_trends(tx)
    if not ct.empty:
        st.dataframe(ct, use_container_width=True, hide_index=True)
    else:
        st.info("No category spending trends available.")

    st.subheader("Seasonal spending pattern")
    ssp = seasonal_spending_patterns(tx)
    if not ssp.empty:
        st.dataframe(ssp, use_container_width=True, hide_index=True)
    else:
        st.info("No seasonal patterns available.")

    st.subheader("Rolling spending average")
    rsa = rolling_spending_average(tx)
    if not rsa.empty:
        st.line_chart(rsa.set_index("date")[["spending", "rolling_average"]])
    else:
        st.info("No daily expense history available for rolling averages.")

    st.subheader("Why transactions were flagged")
    anoms = anomaly_explanations(tx)
    if anoms:
        anom_rows = [
            {
                "Transaction ID": a["transaction_id"],
                "Description": a["description"],
                "Amount": fmt_money(a["amount"], 2),
                "Signals": "; ".join(a["reasons"]),
            }
            for a in anoms
        ]
        st.dataframe(anom_rows, use_container_width=True, hide_index=True)
    else:
        st.success("No anomalous transactions flagged.")

    st.subheader("Percentile outliers")
    outliers = percentile_outliers(tx)
    if outliers:
        st.dataframe(outliers, use_container_width=True, hide_index=True)
    else:
        st.info("At least 4 expense transactions are required to compute percentile outliers.")

    st.subheader("What-if scenario simulator")
    s1, s2 = st.columns(2)
    with s1:
        extra = st.number_input("Extra monthly spending", min_value=0.0, value=0.0, step=500.0)
    with s2:
        income = st.number_input("Monthly income change", value=0.0, step=500.0)
    sc = scenario(tx, balance(), extra, income)
    r1, r2 = st.columns(2)
    r1.metric("Base projected month-end balance", fmt_money(sc["base_projected_balance"]))
    r2.metric(
        "Scenario projected balance",
        fmt_money(sc["scenario_projected_balance"]),
        delta=fmt_money(sc["scenario_projected_balance"] - sc["base_projected_balance"]),
    )


render()
