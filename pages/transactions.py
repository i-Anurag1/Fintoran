import pandas as pd
import streamlit as st

from database import db
from services.import_pipeline import commit_preview, safe_export_csv, validate_and_preview
from ui.context import current_user, fmt_money, page_header, transactions


def _render_column_mapper(user_id: int, filename: str, raw_bytes: bytes, preview: dict):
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


def render():
    page_header("Transactions", "Import, validate, enrich, review, and manage your personal transaction dataset.")
    u = current_user()

    upload = st.file_uploader("Bank statement CSV", type=["csv"])
    if upload:
        raw_bytes = upload.getvalue()
        custom_map = st.session_state.get("custom_csv_mapping")
        preview = validate_and_preview(u["id"], upload.name, raw_bytes, mapping=custom_map)

        if preview["status"] == "mapping_required":
            _render_column_mapper(u["id"], upload.name, raw_bytes, preview)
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
                st.warning("This file was already imported for this account. Check 'Replace existing transactions' to re-import.")

            c_btn1, c_btn2 = st.columns([2, 1])
            with c_btn1:
                if st.button("Commit import", type="primary", disabled=preview["duplicate_import"] and not replace):
                    res = commit_preview(u["id"], preview, replace)
                    if res.get("status") == "success":
                        st.session_state.pop("custom_csv_mapping", None)
                        st.success(f"Imported {res['transactions_loaded']} transactions ({res['rejected']} rejected).")
                        st.rerun()
                    else:
                        st.error(res.get("error", "Import failed."))
            with c_btn2:
                if custom_map and st.button("Reset column mapping"):
                    st.session_state.pop("custom_csv_mapping", None)
                    st.rerun()

    tx = transactions()
    df = pd.DataFrame(tx)
    if not df.empty:
        st.subheader("Dataset")
        categories = sorted(df["category"].dropna().astype(str).unique().tolist()) if "category" in df else []
        c1, c2, c3 = st.columns(3)
        with c1:
            search = st.text_input("Search merchant or description")
        with c2:
            category_filter = st.selectbox("Category filter", ["All"] + categories)
        with c3:
            type_filter = st.selectbox("Type filter", ["All", "debit", "credit"])

        view = df.copy()
        if search:
            q = search.lower()
            view = view[
                view.apply(
                    lambda r: q in str(r.get("description", "")).lower() or q in str(r.get("merchant", "")).lower(),
                    axis=1,
                )
            ]
        if category_filter != "All":
            view = view[view["category"] == category_filter]
        if type_filter != "All":
            view = view[view["type"] == type_filter]

        sort_col = st.selectbox("Sort by", ["date", "amount", "merchant", "category"])
        view = view.sort_values(sort_col, ascending=False)

        if view.empty:
            st.info("No transactions match the current filters.")
        else:
            st.caption(f"Showing {len(view)} of {len(df)} transactions")
            st.dataframe(view, use_container_width=True, hide_index=True)
            st.download_button(
                "Export CSV",
                safe_export_csv(view.to_dict("records")),
                "fintoran_transactions.csv",
                "text/csv",
            )

            st.subheader("Edit or delete transaction")
            tx_options = view["id"].tolist()
            tx_labels = {
                int(r["id"]): f"#{int(r['id'])} · {str(r['date'])[:10]} · {r['description']} ({fmt_money(r['amount'], 2)})"
                for _, r in view.iterrows()
            }
            row_id = st.selectbox("Transaction", tx_options, format_func=lambda x: tx_labels.get(int(x), str(x)))
            current_cat = str(view.loc[view["id"] == row_id, "category"].iloc[0] or "Other")
            new_category = st.text_input("New category", value=current_cat)
            b1, b2 = st.columns(2)
            with b1:
                if st.button("Save category", type="primary"):
                    db.update_transaction_category(u["id"], int(row_id), new_category.strip() or "Other")
                    st.success("Category updated.")
                    st.rerun()
            with b2:
                if st.button("Delete transaction", type="secondary"):
                    if db.delete_transaction(u["id"], int(row_id)):
                        st.success("Transaction deleted.")
                        st.rerun()

        batches = db.list_import_batches(u["id"])
        if batches:
            with st.expander(f"Import history ({len(batches)} batch(es))"):
                st.dataframe(batches, use_container_width=True, hide_index=True)
    else:
        st.info("No transactions yet — import a CSV to unlock personal analytics.")


render()
