import streamlit as st

from ui.context import balance, budgets, current_user, fmt_money, overview, page_header, transactions


def render():
    current_user()
    page_header("Overview", "A deterministic snapshot of your loaded financial data.")
    o = overview(transactions(), budgets(), balance())

    cols = st.columns(5)
    cols[0].metric("Current balance", fmt_money(o["balance"]))
    cols[1].metric("Monthly income", fmt_money(o["monthly_income"]))
    cols[2].metric("Monthly spending", fmt_money(o["monthly_spending"]))
    cols[3].metric("Savings rate", f"{o['savings_rate']:.1f}%")
    cols[4].metric("Budget used", f"{o['budget_utilization']:.1f}%")

    c1, c2 = st.columns(2)
    with c1:
        st.subheader("Spending categories")
        if o["top_categories"]:
            st.bar_chart(o["top_categories"])
        else:
            st.info("No transactions yet. Import a CSV to unlock analytics.")
    with c2:
        st.subheader("What's happening?")
        if o["monthly_spending"]:
            if o["mom_change_pct"] is None:
                change = "No prior month baseline available yet."
            else:
                direction = "up" if o["mom_change_pct"] > 0 else "down"
                change = f"Spending is **{abs(o['mom_change_pct']):.1f}% {direction}** versus the prior month."
            st.write(change)
            st.metric("Projected month-end balance", fmt_money(o["projected_month_end_balance"]))
            if o["recurring_payments"]:
                st.caption(f"Detected {len(o['recurring_payments'])} recurring payment pattern(s).")
        else:
            st.info("Load transactions to generate a grounded summary.")

    st.subheader("Recent transactions")
    if o["recent_transactions"]:
        st.dataframe(o["recent_transactions"], use_container_width=True, hide_index=True)
    else:
        st.info("No recent transactions to display.")
    st.caption(f"Data as of {o['data_as_of'] or 'not available'}. Calculations are deterministic.")


render()
