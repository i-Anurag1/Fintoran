import os
import pandas as pd
import streamlit as st

from database import db
from services.import_pipeline import commit_preview, safe_export_csv, validate_and_preview
from services.rules_engine import parse_nl_rule, save_and_apply_rule
from ui.context import current_user, fmt_money, page_header

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(BASE_DIR, "data")


def _render_column_mapper(preview: dict):
    st.warning("Map the required columns before importing.")
    cols = preview["columns"]
    detected = preview.get("mapping") or {}

    def _default_index(options, target):
        val = detected.get(target)
        return options.index(val) if val in options else 0

    with st.form("csv_column_mapping"):
        c1, c2, c3 = st.columns(3)
        with c1:
            date_col = st.selectbox("Date column *", cols, index=_default_index(cols, "date"))
            type_col = st.selectbox("Type column (optional)", ["(Auto from sign)"] + cols)
        with c2:
            desc_col = st.selectbox("Description column *", cols, index=_default_index(cols, "description"))
            cat_col = st.selectbox("Category column (optional)", ["(Auto-categorize)"] + cols)
        with c3:
            amt_col = st.selectbox("Amount column *", cols, index=_default_index(cols, "amount"))
            ccy_col = st.selectbox("Currency column (optional)", ["(Default INR)"] + cols)

        apply_map = st.form_submit_button("Apply column mapping", type="primary")

    if apply_map:
        custom_map = {"date": date_col, "description": desc_col, "amount": amt_col}
        if not type_col.startswith("("):
            custom_map["type"] = type_col
        if not cat_col.startswith("("):
            custom_map["category"] = cat_col
        if not ccy_col.startswith("("):
            custom_map["currency"] = ccy_col
        st.session_state["custom_csv_mapping"] = custom_map
        st.rerun()


def _render_ledger_tab(u: dict):
    stats = db.get_transaction_stats(u["id"])
    if not stats or stats.get("total_count", 0) == 0:
        st.info("No transactions yet — switch to the **Import & Demo** tab to load your CSV or sample data.")
        return

    all_rows = db.get_all_transactions(u["id"])
    categories = sorted({str(r.get("category") or "Other") for r in all_rows})

    c1, c2, c3, c4 = st.columns([2, 1.2, 1, 1])
    with c1:
        search = st.text_input("Search merchant or description")
    with c2:
        category_filter = st.selectbox("Category", ["All"] + categories)
    with c3:
        type_filter = st.selectbox("Type", ["All", "debit", "credit"])
    with c4:
        sort_col = st.selectbox("Sort by", ["date", "amount", "merchant", "category"])

    page_size = 50
    page_num = int(st.session_state.get("ledger_page_num", 1))
    res = db.get_transactions_page(
        u["id"],
        limit=page_size,
        offset=(page_num - 1) * page_size,
        search=search or None,
        category=category_filter,
        txn_type=type_filter,
        sort_by=sort_col,
        descending=True,
    )
    rows = res["rows"]
    total = res["total"]

    if not rows:
        st.info("No transactions match the current filters.")
        if page_num > 1:
            st.session_state.ledger_page_num = 1
        return

    total_pages = max(1, (total + page_size - 1) // page_size)
    st.caption(f"Showing {len(rows)} of {total} matching transactions (Page {page_num}/{total_pages})")

    view_df = pd.DataFrame(rows)
    display_cols = [c for c in ("id", "date", "description", "merchant", "category", "type", "amount", "currency", "is_recurring", "is_anomaly") if c in view_df.columns]
    edited_df = st.data_editor(
        view_df[display_cols],
        use_container_width=True,
        hide_index=True,
        disabled=[c for c in display_cols if c != "category"],
        key="ledger_editor",
    )

    a1, a2, a3, a4 = st.columns([1.4, 1.2, 1, 1])
    with a1:
        if st.button("Save inline category edits", type="primary"):
            updates = 0
            for orig, new in zip(view_df.to_dict("records"), edited_df.to_dict("records")):
                new_cat = str(new.get("category") or "Other").strip() or "Other"
                if new_cat != str(orig.get("category") or "Other"):
                    if db.update_transaction_category(u["id"], int(orig["id"]), new_cat):
                        updates += 1
            if updates:
                db.log_audit(u["id"], "bulk_category_edit", "transaction", "", {"count": updates})
                st.success(f"Updated {updates} transaction(s).")
                st.rerun()
            else:
                st.info("No category changes detected.")
    with a2:
        st.download_button(
            "Export filtered CSV",
            safe_export_csv(edited_df.to_dict("records")),
            "fintoran_transactions.csv",
            "text/csv",
            use_container_width=True,
        )
    with a3:
        if page_num > 1 and st.button("Previous page", use_container_width=True):
            st.session_state.ledger_page_num = page_num - 1
            st.rerun()
    with a4:
        if page_num < total_pages and st.button("Next page", use_container_width=True):
            st.session_state.ledger_page_num = page_num + 1
            st.rerun()

    with st.expander("Delete a transaction"):
        tx_labels = {
            int(r["id"]): f"#{int(r['id'])} · {str(r['date'])[:10]} · {r['description']} ({fmt_money(r['amount'], 2)})"
            for r in rows
        }
        del_id = st.selectbox("Select transaction to remove", list(tx_labels.keys()), format_func=lambda x: tx_labels[x])
        if st.button("Delete transaction", type="secondary"):
            if db.delete_transaction(u["id"], int(del_id)):
                db.log_audit(u["id"], "transaction_deleted", "transaction", str(del_id))
                st.success("Transaction deleted.")
                st.rerun()


def _render_import_tab(u: dict):
    upload = st.file_uploader("Upload bank statement CSV", type=["csv"])
    if upload:
        raw_bytes = upload.getvalue()
        custom_map = st.session_state.get("custom_csv_mapping")
        preview = validate_and_preview(u["id"], upload.name, raw_bytes, mapping=custom_map)

        if preview["status"] == "mapping_required":
            _render_column_mapper(preview)
        elif preview["status"] == "error":
            st.error(preview["error"])
        else:
            st.subheader("Import preview")
            st.dataframe(preview["preview"], use_container_width=True, hide_index=True)
            st.caption(f"Accepted: {len(preview['rows'])} · Rejected: {len(preview['errors'])}")
            if preview["errors"]:
                with st.expander(f"Rejected rows ({len(preview['errors'])})"):
                    st.dataframe(preview["errors"][:25], use_container_width=True, hide_index=True)

            replace = st.checkbox("Replace existing transactions", value=False)
            if preview["duplicate_import"] and not replace:
                st.warning("This file was already imported. Check 'Replace existing transactions' to re-import.")

            c1, c2 = st.columns([2, 1])
            with c1:
                if st.button("Commit import", type="primary", disabled=preview["duplicate_import"] and not replace):
                    res = commit_preview(u["id"], preview, replace)
                    if res.get("status") == "success":
                        st.session_state.pop("custom_csv_mapping", None)
                        st.success(f"Imported {res['transactions_loaded']} transactions ({res['rejected']} rejected).")
                        st.rerun()
                    else:
                        st.error(res.get("error", "Import failed."))
            with c2:
                if custom_map and st.button("Reset mapping"):
                    st.session_state.pop("custom_csv_mapping", None)
                    st.rerun()

    st.divider()
    st.subheader("Demo datasets")
    d1, d2 = st.columns(2)
    with d1:
        if st.button("Load 12-month realistic dataset", use_container_width=True):
            path = os.path.join(DATA_DIR, "multi_month_demo.csv")
            with open(path, "rb") as fh:
                p = validate_and_preview(u["id"], "multi_month_demo.csv", fh.read(), source="multi_month_demo")
            if p["status"] == "preview":
                res = commit_preview(u["id"], p, replace_existing=True)
                st.success(f"Loaded {res['transactions_loaded']} transactions.")
                st.rerun()
    with d2:
        if st.button("Load quick sample dataset", use_container_width=True):
            path = os.path.join(DATA_DIR, "sample_transactions.csv")
            with open(path, "rb") as fh:
                p = validate_and_preview(u["id"], "sample_transactions.csv", fh.read(), source="demo_synthetic")
            if p["status"] == "preview":
                res = commit_preview(u["id"], p, replace_existing=True)
                st.success(f"Loaded {res['transactions_loaded']} transactions.")
                st.rerun()

    batches = db.list_import_batches(u["id"])
    if batches:
        st.subheader("Import provenance batches")
        st.dataframe(batches, use_container_width=True, hide_index=True)


def _render_rules_tab(u: dict):
    st.caption("Write plain-English categorization rules compiled into zero-LLM deterministic rules for future imports.")
    with st.form("nl_rule_form", clear_on_submit=True):
        instruction = st.text_input(
            "Natural-language rule",
            placeholder="e.g., Categorize Swiggy under 250 as Snacks",
        )
        if st.form_submit_button("Compile & Save Rule", type="primary"):
            try:
                spec = parse_nl_rule(instruction)
                save_and_apply_rule(u["id"], spec)
                st.success(f"Rule saved: match '{spec['merchant_pattern']}' -> {spec['target_category']}")
                st.rerun()
            except ValueError as exc:
                st.error(str(exc))

    rules = db.list_rules(u["id"])
    if rules:
        st.dataframe(rules, use_container_width=True, hide_index=True)
        rid = st.selectbox("Select rule to delete", [r["id"] for r in rules], format_func=lambda x: next((r["name"] for r in rules if r["id"] == x), str(x)))
        if st.button("Delete selected rule"):
            db.delete_rule(u["id"], int(rid))
            st.success("Rule deleted.")
            st.rerun()
    else:
        st.info("No custom categorization rules configured yet.")


def render():
    page_header("Ledger & Rules", "Paginated transaction ledger, vectorized CSV import, and deterministic categorization rules.")
    u = current_user()
    t1, t2, t3 = st.tabs(["Ledger", "Import & Demo Data", "Categorization Rules"])
    with t1:
        _render_ledger_tab(u)
    with t2:
        _render_import_tab(u)
    with t3:
        _render_rules_tab(u)


render()
