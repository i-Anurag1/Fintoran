import streamlit as st

from analytics.financial import _expense_mask, frame
from database import db
from ui.context import budgets, current_user, fmt_money, page_header, transactions


def render():
    page_header("Budgets", "Set category limits and compare them with deterministic spending totals.")
    u = current_user()
    existing = budgets()
    tx = transactions()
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
            st.success(f"Saved budget for {cat}.")
            st.rerun()
    with b2:
        if cat in existing and st.button("Remove budget", type="secondary"):
            db.delete_budget(u["id"], cat)
            st.success(f"Removed budget for {cat}.")
            st.rerun()

    df = frame(tx)
    current_budgets = budgets()
    variance = []
    spent = {}
    if not df.empty:
        latest = df.date.max().to_period("M")
        cur = df[df.date.dt.to_period("M") == latest]
        spent = (
            cur[_expense_mask(cur)]
            .groupby("category")
            .amount.apply(lambda x: float(x.abs().sum()))
            .to_dict()
        )

    for k, v in sorted(current_budgets.items()):
        s = float(spent.get(k, 0.0))
        lim = float(v)
        pct = (s / lim * 100.0) if lim > 0 else 0.0
        variance.append(
            {
                "Category": k,
                "Monthly Limit": fmt_money(lim),
                "Spent (Latest Month)": fmt_money(s),
                "Variance": fmt_money(lim - s),
                "Used %": round(pct, 1),
                "Status": "Over budget" if lim > 0 and s > lim else "On track",
            }
        )

    st.subheader("Budget variance")
    if variance:
        total_limit = sum(float(v) for v in current_budgets.values())
        total_spent = sum(float(spent.get(k, 0.0)) for k in current_budgets)
        m1, m2, m3 = st.columns(3)
        m1.metric("Total budgeted", fmt_money(total_limit))
        m2.metric("Spent in budgeted categories", fmt_money(total_spent))
        m3.metric("Remaining", fmt_money(total_limit - total_spent))
        st.dataframe(variance, use_container_width=True, hide_index=True)

        for row in variance:
            pct_norm = min(max(row["Used %"] / 100.0, 0.0), 1.0)
            st.caption(f"{row['Category']} — {row['Spent (Latest Month)']} / {row['Monthly Limit']} ({row['Used %']}%)")
            st.progress(pct_norm)
    else:
        st.info("No budgets configured yet. Select a category above to set a monthly limit.")


render()
