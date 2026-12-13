import os
import streamlit as st

from analytics.cashflow_sim import simulate_cashflow
from analytics.financial import health_score, overview
from analytics.leaks import detect_leaks
from auth import auth
from database import db
from providers.cache import provider_cache, query_cache
from rag.document_store import delete, ingest, reindex, reset_user_documents, search
from services.reconciliation import reconcile_document
from ui.context import balance, budgets, current_user, fmt_money, memory, page_header, transactions


def _build_monthly_report(user: dict) -> str:
    tx = transactions(apply_window=False)
    bdg = budgets()
    bal = balance()
    ov = overview(tx, bdg, bal)
    hs = health_score(tx, bdg, bal)
    sim = simulate_cashflow(tx, bal, days=60)
    leaks = detect_leaks(tx)
    recon = db.list_reconciliation_links(user["id"])

    lines = [
        f"# Fintoran Monthly Financial Intelligence Report — {user['username']}",
        f"Generated as of data date: `{ov['data_as_of'] or 'N/A'}`",
        "",
        "## 1. Executive Summary",
        f"- **Financial Health Score**: {hs['score']}/100 (Grade {hs['grade']})",
        f"- **Current Balance**: {fmt_money(ov['balance'])}",
        f"- **Monthly Income**: {fmt_money(ov['monthly_income'])}",
        f"- **Monthly Spending**: {fmt_money(ov['monthly_spending'])}",
        f"- **Savings Rate**: {ov['savings_rate']:.1f}%",
        f"- **Cash Runway**: {sim['runway_months']:.1f} months",
        f"- **60-Day Cash Cliff Minimum**: {fmt_money(sim['min_projected_balance'])} on `{sim['cash_cliff_date']}`",
        f"- **Safe Daily Discretionary Spend**: {fmt_money(sim['safe_daily_spend'])}",
        "",
        "## 2. Silent Leaks & Subscription Price Creep",
        f"- Estimated annual savings opportunity: {fmt_money(leaks['estimated_annual_savings'])}",
    ]
    for h in leaks["price_hikes"]:
        lines.append(f"  - {h['merchant']}: +{h['pct_increase']:.1f}% ({fmt_money(h['previous_amount'])} -> {fmt_money(h['latest_amount'])})")

    lines.extend(["", "## 3. Document Reconciliation Summary"])
    lines.append(f"- Total reconciliation links: {len(recon)}")
    lines.append(f"- Unmatched document line items: {sum(1 for r in recon if r['status'] == 'unmatched_doc_item')}")
    lines.append("")
    lines.append("*Informational financial intelligence generated deterministically by Fintoran.*")
    return "\n".join(lines)


def _render_documents_tab(u: dict):
    f = st.file_uploader("Upload PDF, TXT, Markdown, or CSV", type=["pdf", "txt", "md", "markdown", "csv"])
    if f and st.button("Index document", type="primary"):
        try:
            res = ingest(u["id"], f.name, f.getvalue(), f.type or "application/octet-stream")
            if res.get("status") == "success":
                doc = res["document"]
                st.success(f"Indexed {doc['filename']} ({doc['chunks']} chunks).")
                st.rerun()
            elif res.get("status") == "duplicate":
                st.warning(f"Document '{res['document']['filename']}' is already indexed.")
            else:
                st.error(res.get("message", "Could not index document."))
        except ValueError as exc:
            st.error(str(exc))

    docs = db.get_documents(u["id"])
    st.subheader("Indexed Private Documents")
    if docs:
        st.dataframe(docs, use_container_width=True, hide_index=True)
    else:
        st.info("No private documents uploaded yet.")

    st.subheader("Hybrid Document Search (BM25 + Dense Vector RRF)")
    q = st.text_input("Search across uploaded documents")
    doc_labels = {d["document_id"]: f"{d['filename']} ({d['document_id'][:8]})" for d in docs}
    selected_doc = "All"
    if docs:
        selected_doc = st.selectbox(
            "Filter by document",
            ["All"] + [d["document_id"] for d in docs],
            format_func=lambda x: "All" if x == "All" else doc_labels.get(x, x),
        )
    if q:
        hits = search(u["id"], q, document_id=None if selected_doc == "All" else selected_doc)
        if not hits:
            st.info("No matching passages found.")
        for r in hits:
            st.markdown(
                f'<div class="source-card"><strong>{r["citation"]}</strong> · RRF {r.get("rrf_score", 0):.4f}<br/>{r["text"]}</div>',
                unsafe_allow_html=True,
            )

    if docs:
        st.subheader("Cross-Modal Ledger Reconciliation & Document Management")
        did = st.selectbox(
            "Select document",
            [d["document_id"] for d in docs],
            key="manage_doc",
            format_func=lambda x: doc_labels.get(x, x),
        )
        c1, c2, c3 = st.columns(3)
        with c1:
            if st.button("Reconcile with Ledger", type="primary"):
                recon = reconcile_document(u["id"], did)
                if recon["status"] == "ok":
                    st.success(
                        f"Extracted {recon['total_items']} line item(s): "
                        f"{recon['matched']} matched, {recon['unmatched']} unmatched, "
                        f"{recon['potential_duplicates']} potential duplicate(s)."
                    )
                else:
                    st.error(recon.get("message", "Reconciliation failed."))
        with c2:
            if st.button("Re-index document"):
                res = reindex(u["id"], did)
                if res.get("status") == "success":
                    st.success(res.get("message", "Document re-indexed."))
                else:
                    st.error(res.get("message", "Re-indexing failed."))
        with c3:
            if st.button("Delete document"):
                delete(u["id"], did)
                st.success("Document deleted.")
                st.rerun()

        links = db.list_reconciliation_links(u["id"], did)
        if links:
            st.dataframe(links, use_container_width=True, hide_index=True)


def _render_memory_tab():
    mem = memory()
    st.metric("Stored memory items (deduplicated)", mem.collection.count())
    with st.form("add_preference_form", clear_on_submit=True):
        pref = st.text_input("Save a long-term financial preference or goal", placeholder="e.g., Keep dining out under 4,000/month")
        if st.form_submit_button("Save preference", type="primary") and pref.strip():
            mem.add_preference(pref.strip())
            st.success("Preference saved.")
            st.rerun()

    q = st.text_input("Search stored memory")
    if q:
        results = mem.retrieve_relevant(q, k=5)
        if results:
            st.dataframe(results, use_container_width=True, hide_index=True)
        else:
            st.info("No relevant memories found.")

    if st.button("Reset conversation memory", type="secondary"):
        mem.clear()
        st.success("Conversation memory reset.")
        st.rerun()


def _render_account_and_telemetry_tab(u: dict):
    st.subheader("Financial Profile")
    profile = db.get_user_profile(u["id"])
    currency = st.text_input("Base currency", value=profile.get("base_currency") or "INR", max_chars=8)
    income = st.number_input("Optional monthly income", min_value=0.0, value=float(profile.get("monthly_income") or 0.0), step=1000.0)
    goals = st.text_area("Financial goals", value=profile.get("financial_goals") or "", max_chars=1000)
    if st.button("Save financial profile", type="primary"):
        db.update_user_profile(
            u["id"],
            currency.strip().upper() or "INR",
            income or None,
            goals.strip() or None,
            current_balance=st.session_state.get("current_balance"),
        )
        db.log_audit(u["id"], "profile_updated", "user_profile", str(u["id"]))
        st.success("Financial profile saved.")
        st.rerun()

    st.subheader("FinOps & AI Telemetry")
    runs = db.list_agent_runs(u["id"], limit=30)
    pc_stats = provider_cache.stats()
    qc_stats = query_cache.stats()
    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Logged Copilot Runs", len(runs))
    avg_ms = (sum(r["latency_ms"] for r in runs) / len(runs)) if runs else 0.0
    m2.metric("Avg Latency", f"{avg_ms:.0f} ms")
    m3.metric("Provider Cache Hit %", f"{pc_stats['hit_rate_pct']:.1f}%")
    m4.metric("Query Cache Hit %", f"{qc_stats['hit_rate_pct']:.1f}%")
    if runs:
        with st.expander("Recent Copilot telemetry runs"):
            st.dataframe(runs, use_container_width=True, hide_index=True)

    st.subheader("Configuration & Provider Status")
    st.write(
        {
            "Username": u["username"],
            "Groq configured": bool(os.getenv("GROQ_API_KEY")),
            "FRED configured": bool(os.getenv("FRED_API_KEY")),
            "SEC user agent configured": bool(os.getenv("SEC_USER_AGENT")),
            "Primary Model": os.getenv("GROQ_MODEL") or "openai/gpt-oss-120b",
        }
    )

    st.subheader("Security & Privacy Controls")
    with st.form("change_pw_form", clear_on_submit=True):
        cur_pw = st.text_input("Current password", type="password")
        new_pw = st.text_input("New password", type="password")
        if st.form_submit_button("Update password"):
            res = auth.change_password(u["id"], cur_pw, new_pw)
            if res["success"]:
                st.success(res["message"])
            else:
                st.error(res["message"])

    c1, c2 = st.columns(2)
    with c1:
        if st.button("Reset my financial data", type="secondary"):
            reset_user_documents(u["id"])
            db.reset_user_data(u["id"])
            st.session_state.current_balance = 25000.0
            st.success("Financial data and private document records reset.")
            st.rerun()
    with c2:
        if st.button("Log out", type="primary"):
            for key in ("user", "agent", "memory", "chat_history", "last_trace", "last_metadata", "current_balance", "market_active_query"):
                st.session_state.pop(key, None)
            st.rerun()

    audits = db.list_audit_logs(u["id"], limit=20)
    if audits:
        with st.expander("Audit log (latest 20 events)"):
            st.dataframe(audits, use_container_width=True, hide_index=True)


def render():
    page_header("Vault & Account", "Private documents, PDF-to-ledger reconciliation, AI memory, FinOps telemetry, and reporting.")
    u = current_user()
    t1, t2, t3, t4 = st.tabs(["Documents & Reconciliation", "AI Memory", "Account & Telemetry", "Intelligence Report"])
    with t1:
        _render_documents_tab(u)
    with t2:
        _render_memory_tab()
    with t3:
        _render_account_and_telemetry_tab(u)
    with t4:
        report_md = _build_monthly_report(u)
        st.download_button(
            "Download Monthly Intelligence Report (.md)",
            report_md.encode("utf-8"),
            "fintoran_intelligence_report.md",
            "text/markdown",
            type="primary",
        )
        st.markdown(report_md)


render()
