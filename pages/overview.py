import altair as alt
import pandas as pd
import streamlit as st

from analytics.cashflow_sim import simulate_cashflow
from analytics.financial import health_score, income_vs_expense, overview, proactive_alerts
from database import db
from ui.context import balance, budgets, current_user, fmt_money, page_header, transactions


def render():
    u = current_user()
    page_header("Command Center", "Financial Health Score, proactive alerts, cash-cliff runway, and deterministic KPIs.")

    tx = transactions(apply_window=True)
    all_tx = transactions(apply_window=False)
    from analytics.financial import frame
    df_tx = frame(tx)
    df_all = df_tx if len(tx) == len(all_tx) else frame(all_tx)
    bdg = budgets()
    bal = balance()
    ov = overview(df_tx, bdg, bal)
    hs = health_score(df_all if not df_all.empty else df_tx, bdg, bal, ov=ov if len(tx) == len(all_tx) else None)
    alerts = proactive_alerts(df_all if not df_all.empty else df_tx, bdg, bal, db.list_reconciliation_links(u["id"]))
    sim = simulate_cashflow(df_all if not df_all.empty else df_tx, bal, days=60)

    # Top KPI & Health Score Strip
    k1, k2, k3, k4, k5 = st.columns(5)
    k1.metric("Health Score", f"{hs['score']}/100 ({hs['grade']})", delta=f"{hs.get('runway_months', 0):.1f} mo runway")
    k2.metric("Current Balance", fmt_money(ov["balance"]))
    k3.metric("Monthly Income", fmt_money(ov["monthly_income"]))
    k4.metric("Monthly Spending", fmt_money(ov["monthly_spending"]))
    k5.metric("Safe Daily Spend", fmt_money(sim["safe_daily_spend"]), delta=f"Savings {ov['savings_rate']:.1f}%")

    if not tx:
        st.info("No transactions loaded yet. Import a CSV or load a demo dataset from **Ledger & Rules** or the sidebar.")
        return

    # Proactive Action Feed
    if alerts:
        st.subheader("Proactive Action Feed")
        for a in alerts[:4]:
            cls = "alert-high" if a["severity"] == "high" else "alert-medium"
            st.markdown(
                f'<div class="{cls}"><strong>{a["title"]}</strong><br/><span>{a["detail"]}</span></div>',
                unsafe_allow_html=True,
            )

    # Charts Row 1: Cash Flow vs Net & 60-Day Cash Cliff Runway
    c1, c2 = st.columns(2)
    with c1:
        st.subheader("Monthly Income vs. Expense")
        ive = income_vs_expense(tx)
        if not ive.empty:
            melted = ive.melt(id_vars=["period"], value_vars=["income", "expense"], var_name="Flow", value_name="Amount")
            chart = (
                alt.Chart(melted)
                .mark_bar(cornerRadiusTopLeft=4, cornerRadiusTopRight=4)
                .encode(
                    x=alt.X("period:N", title="Month"),
                    y=alt.Y("Amount:Q", title="Amount"),
                    color=alt.Color("Flow:N", scale=alt.Scale(domain=["income", "expense"], range=["#059669", "#2563EB"])),
                    xOffset="Flow:N",
                    tooltip=["period", "Flow", alt.Tooltip("Amount:Q", format=",.0f")],
                )
                .properties(height=280)
            )
            st.altair_chart(chart, use_container_width=True)
        else:
            st.info("Not enough periods for cash-flow comparison.")

    with c2:
        st.subheader("60-Day Cash-Cliff Runway")
        days_df = pd.DataFrame(sim.get("days", []))
        if not days_df.empty:
            line = (
                alt.Chart(days_df)
                .mark_area(line={"color": "#2563EB"}, color=alt.Gradient(
                    gradient="linear",
                    stops=[alt.GradientStop(color="#DBEAFE", offset=0), alt.GradientStop(color="rgba(255,255,255,0)", offset=1)],
                    x1=1, x2=1, y1=1, y2=0,
                ))
                .encode(
                    x=alt.X("date:T", title="Date"),
                    y=alt.Y("projected_balance:Q", title="Projected Balance"),
                    tooltip=["date:T", alt.Tooltip("projected_balance:Q", format=",.0f"), alt.Tooltip("scheduled_bills:Q", format=",.0f")],
                )
                .properties(height=280)
            )
            zero_rule = alt.Chart(pd.DataFrame({"y": [0]})).mark_rule(color="#E11D48", strokeDash=[4, 4]).encode(y="y:Q")
            st.altair_chart(line + zero_rule, use_container_width=True)
            st.caption(
                f"Lowest projected balance: **{fmt_money(sim['min_projected_balance'])}** on `{sim['cash_cliff_date']}`."
            )
        else:
            st.info("Insufficient history to simulate cash runway.")

    # Row 2: Top Categories & Health Breakdown
    b1, b2 = st.columns([1.4, 1])
    with b1:
        st.subheader("Top Spending Categories (Latest Month)")
        if ov["top_categories"]:
            cat_df = pd.DataFrame(
                [{"Category": k, "Spending": v} for k, v in ov["top_categories"].items()]
            )
            cat_chart = (
                alt.Chart(cat_df)
                .mark_bar(cornerRadiusTopRight=5, cornerRadiusBottomRight=5, color="#2563EB")
                .encode(
                    y=alt.Y("Category:N", sort="-x", title=""),
                    x=alt.X("Spending:Q", title="Amount"),
                    tooltip=["Category", alt.Tooltip("Spending:Q", format=",.0f")],
                )
                .properties(height=240)
            )
            st.altair_chart(cat_chart, use_container_width=True)
        else:
            st.info("No category spending data in the selected window.")

    with b2:
        st.subheader("Health Score Breakdown")
        if hs["components"]:
            comp_df = pd.DataFrame(
                [{"Pillar": k, "Points": v} for k, v in hs["components"].items()]
            )
            st.dataframe(comp_df, use_container_width=True, hide_index=True)
            st.caption(hs["summary"])

    st.subheader("Recent Transactions")
    if ov["recent_transactions"]:
        st.dataframe(ov["recent_transactions"], use_container_width=True, hide_index=True)
    st.caption(f"Data as of {ov['data_as_of'] or 'not available'} · Calculations are 100% deterministic.")


render()
