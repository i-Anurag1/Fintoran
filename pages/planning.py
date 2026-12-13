import altair as alt
import pandas as pd
import streamlit as st

from analytics.cashflow_sim import simulate_cashflow
from analytics.financial import (
    _expense_mask,
    anomaly_explanations,
    category_trends,
    frame,
    merchant_concentration,
    recurring,
    rolling_spending_average,
)
from analytics.forecast import compare
from analytics.leaks import detect_leaks
from database import db
from ui.context import balance, budgets, current_user, fmt_money, page_header, transactions


def _render_budgets_tab(u: dict, tx: list[dict]):
    existing = budgets()
    categories = sorted(set(existing) | {x.get("category") or "Other" for x in tx})
    if not categories:
        categories = ["Food & Dining", "Shopping", "Transport", "Subscriptions", "Rent", "Bills & Utilities"]

    c1, c2 = st.columns([2, 1])
    with c1:
        cat = st.selectbox("Category", categories)
    with c2:
        limit = st.number_input("Monthly limit", min_value=0.0, value=float(existing.get(cat, 0.0)), step=500.0)

    b1, b2 = st.columns(2)
    with b1:
        if st.button("Save budget", type="primary"):
            db.set_budget(u["id"], cat, limit)
            db.log_audit(u["id"], "budget_saved", "budget", cat, {"limit": limit})
            st.success(f"Saved budget for {cat}.")
            st.rerun()
    with b2:
        if cat in existing and st.button("Remove budget", type="secondary"):
            db.delete_budget(u["id"], cat)
            st.success(f"Removed budget for {cat}.")
            st.rerun()

    df = frame(tx)
    current_budgets = budgets()
    spent = {}
    month_elapsed_ratio = 1.0
    if not df.empty:
        latest_ts = df.date.max()
        month_elapsed_ratio = latest_ts.day / max(latest_ts.days_in_month, 1)
        cur = df[df.date.dt.to_period("M") == latest_ts.to_period("M")]
        spent = (
            cur[_expense_mask(cur)]
            .groupby("category")
            .amount.apply(lambda x: float(x.abs().sum()))
            .to_dict()
        )

    variance = []
    for k, v in sorted(current_budgets.items()):
        s = float(spent.get(k, 0.0))
        lim = float(v)
        pct = (s / lim * 100.0) if lim > 0 else 0.0
        if lim > 0 and s > lim:
            status = "Over budget"
        elif lim > 0 and (pct / 100.0) > month_elapsed_ratio + 0.2:
            status = "Fast pace"
        else:
            status = "On track"
        variance.append(
            {
                "Category": k,
                "Monthly Limit": fmt_money(lim),
                "Spent (Latest Month)": fmt_money(s),
                "Variance": fmt_money(lim - s),
                "Used %": round(pct, 1),
                "Pace Status": status,
            }
        )

    if variance:
        total_limit = sum(float(v) for v in current_budgets.values())
        total_spent = sum(float(spent.get(k, 0.0)) for k in current_budgets)
        m1, m2, m3 = st.columns(3)
        m1.metric("Total budgeted", fmt_money(total_limit))
        m2.metric("Spent in budgeted categories", fmt_money(total_spent))
        m3.metric("Remaining", fmt_money(total_limit - total_spent))
        st.dataframe(variance, use_container_width=True, hide_index=True)

        for row in variance:
            st.caption(f"{row['Category']} — {row['Spent (Latest Month)']} / {row['Monthly Limit']} ({row['Used %']}% · {row['Pace Status']})")
            st.progress(min(max(row["Used %"] / 100.0, 0.0), 1.0))
    else:
        st.info("No budgets configured yet.")


def _render_leaks_and_anomalies_tab(tx: list[dict]):
    if not tx:
        st.info("Load transactions first.")
        return

    leaks = detect_leaks(tx)
    rec = recurring(tx)
    anoms = anomaly_explanations(tx)

    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Recurring merchants", len(rec))
    m2.metric("Price hikes detected", len(leaks["price_hikes"]))
    m3.metric("Est. annual savings", fmt_money(leaks["estimated_annual_savings"]))
    m4.metric("Flagged anomalies", len(anoms))

    st.subheader("Silent Leak & Price-Creep Detector")
    if leaks["price_hikes"]:
        hike_rows = [
            {
                "Merchant": h["merchant"],
                "Category": h["category"],
                "Previous": fmt_money(h["previous_amount"], 2),
                "Latest": fmt_money(h["latest_amount"], 2),
                "Increase": f"+{h['pct_increase']:.1f}%",
                "Annual Impact": fmt_money(h["annualized_impact"], 2),
            }
            for h in leaks["price_hikes"]
        ]
        st.dataframe(hike_rows, use_container_width=True, hide_index=True)
    else:
        st.success("No recurring price increases detected.")

    if leaks["overlaps"]:
        st.subheader("Overlapping Subscriptions / Discretionary Services")
        st.dataframe(leaks["overlaps"], use_container_width=True, hide_index=True)

    st.subheader("Explainable Spending Anomalies")
    if anoms:
        anom_rows = [
            {
                "ID": a["transaction_id"],
                "Date": a.get("date", ""),
                "Description": a["description"],
                "Amount": fmt_money(a["amount"], 2),
                "Reasons": "; ".join(a["reasons"]),
            }
            for a in anoms
        ]
        st.dataframe(anom_rows, use_container_width=True, hide_index=True)
    else:
        st.info("No statistical anomalies flagged.")


def _render_cashcliff_tab(tx: list[dict]):
    if not tx:
        st.info("Load transactions first.")
        return

    c1, c2, c3 = st.columns(3)
    with c1:
        horizon = st.slider("Simulation horizon (days)", min_value=30, max_value=120, value=60, step=15)
    with c2:
        extra_spend = st.number_input("Extra monthly spend", min_value=0.0, value=0.0, step=1000.0)
    with c3:
        income_delta = st.number_input("Monthly income change", value=0.0, step=1000.0)

    sim = simulate_cashflow(
        tx,
        balance(),
        days=horizon,
        extra_monthly_spend=extra_spend,
        monthly_income_change=income_delta,
    )

    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Minimum Cash Cliff", fmt_money(sim["min_projected_balance"]), delta=sim["cash_cliff_date"])
    m2.metric("End-of-Horizon Balance", fmt_money(sim["end_projected_balance"]))
    m3.metric("Safe Daily Spend", fmt_money(sim["safe_daily_spend"]))
    m4.metric("Cash Runway", f"{sim['runway_months']:.1f} months")

    days_df = pd.DataFrame(sim["days"])
    if not days_df.empty:
        area = (
            alt.Chart(days_df)
            .mark_line(color="#2563EB", strokeWidth=2.5)
            .encode(
                x=alt.X("date:T", title="Date"),
                y=alt.Y("projected_balance:Q", title="Projected Balance"),
                tooltip=["date:T", alt.Tooltip("projected_balance:Q", format=",.0f"), alt.Tooltip("scheduled_in:Q", format=",.0f"), alt.Tooltip("scheduled_bills:Q", format=",.0f")],
            )
            .properties(height=320)
        )
        zero_rule = alt.Chart(pd.DataFrame({"y": [0]})).mark_rule(color="#E11D48", strokeDash=[4, 4]).encode(y="y:Q")
        st.altair_chart(area + zero_rule, use_container_width=True)


def _render_forecast_tab(tx: list[dict]):
    if not tx:
        st.info("Load transactions first.")
        return

    fc = compare(tx)
    models = fc.get("models", {})
    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Naive", fmt_money(models.get("naive", 0.0)))
    m2.metric("Moving Avg", fmt_money(models.get("moving_average", 0.0)))
    m3.metric("Weighted MA", fmt_money(models.get("weighted_moving_average", 0.0)))
    m4.metric("Holt Smoothing", fmt_money(models.get("holt_smoothing", 0.0)))

    st.caption(f"Selected model: **{fc.get('selected')}** · Walk-forward folds: `{fc.get('walk_forward_folds', 0)}`")
    if fc.get("holdout_evaluated"):
        st.info(
            f"Projected next-month spending: **{fmt_money(fc.get('selected_forecast'))}** "
            f"(empirical band: {fmt_money(fc.get('interval_low'))} – {fmt_money(fc.get('interval_high'))})."
        )
        err_rows = [
            {
                "Model": k,
                "Walk-Forward MAE": fc["mae"][k],
                "Walk-Forward MAPE (%)": fc["mape"][k],
            }
            for k in models
        ]
        st.dataframe(err_rows, use_container_width=True, hide_index=True)
    else:
        st.caption(fc.get("limitation", ""))

    c1, c2 = st.columns(2)
    with c1:
        st.subheader("Merchant Concentration")
        mc = merchant_concentration(tx)
        st.metric("Top 10 Merchants Share", f"{mc['top_n_share_pct']:.1f}%")
        if mc["merchants"]:
            st.dataframe(
                [{"Merchant": k, "Total Spend": fmt_money(v, 2)} for k, v in mc["merchants"].items()],
                use_container_width=True,
                hide_index=True,
            )
    with c2:
        st.subheader("7-Day Rolling Daily Spend")
        rsa = rolling_spending_average(tx)
        if not rsa.empty:
            melted = rsa.melt(id_vars=["date"], value_vars=["spending", "rolling_average"], var_name="Series", value_name="Amount")
            chart = (
                alt.Chart(melted)
                .mark_line()
                .encode(
                    x=alt.X("date:T", title="Date"),
                    y=alt.Y("Amount:Q", title="Amount"),
                    color="Series:N",
                    tooltip=["date:T", "Series", alt.Tooltip("Amount:Q", format=",.0f")],
                )
                .properties(height=280)
            )
            st.altair_chart(chart, use_container_width=True)

    ct = category_trends(tx)
    if not ct.empty:
        with st.expander("Monthly category trend matrix"):
            st.dataframe(ct, use_container_width=True, hide_index=True)


def render():
    page_header("Planning & Forecast", "Budgets, silent price-creep leaks, 90-day cash-cliff simulation, and walk-forward forecasts.")
    u = current_user()
    tx = transactions(apply_window=False)

    t1, t2, t3, t4 = st.tabs(["Budgets & Pace", "Silent Leaks & Anomalies", "Cash-Cliff Simulator", "Forecast Backtests"])
    with t1:
        _render_budgets_tab(u, tx)
    with t2:
        _render_leaks_and_anomalies_tab(tx)
    with t3:
        _render_cashcliff_tab(tx)
    with t4:
        _render_forecast_tab(tx)


render()
