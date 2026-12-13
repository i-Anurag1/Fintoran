import streamlit as st

from analytics.financial import anomaly_explanations, recurring
from ui.context import fmt_money, page_header, transactions


def render():
    page_header("Insights", "Explainable anomalies and recurring-payment signals.")
    tx = transactions()
    if not tx:
        st.info("Load transactions first to generate recurring-payment and anomaly insights.")
        return

    rec = recurring(tx)
    anomalies = anomaly_explanations(tx)

    m1, m2, m3 = st.columns(3)
    m1.metric("Recurring merchants", len(rec))
    m2.metric("Est. recurring spend", fmt_money(sum(r["average_amount"] for r in rec)))
    m3.metric("Flagged transactions", len(anomalies))

    st.subheader("Recurring payments")
    if rec:
        rec_rows = [
            {
                "Merchant": r["merchant"],
                "Occurrences": r["occurrences"],
                "Average Amount": fmt_money(r["average_amount"], 2),
                "Last Seen": r["last_date"],
            }
            for r in rec
        ]
        st.dataframe(rec_rows, use_container_width=True, hide_index=True)
    else:
        st.info("No recurring payment patterns detected yet.")

    st.subheader("Explainable anomalies")
    if anomalies:
        rows = [
            {
                "Transaction ID": a["transaction_id"],
                "Description": a["description"],
                "Amount": fmt_money(a["amount"], 2),
                "Reasons": "; ".join(a["reasons"]),
            }
            for a in anomalies
        ]
        st.dataframe(rows, use_container_width=True, hide_index=True)
    else:
        st.success("No unusual transactions flagged under the current deterministic rules.")


render()
