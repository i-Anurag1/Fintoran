import streamlit as st

from database import db
from rag.document_store import delete, ingest, reindex, search
from ui.context import current_user, page_header


def render():
    page_header("Documents / RAG", "Upload private documents, retrieve grounded passages, and cite sources.")
    u = current_user()

    f = st.file_uploader("PDF, TXT, Markdown, or CSV", type=["pdf", "txt", "md", "markdown", "csv"])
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
    st.subheader("Documents")
    if docs:
        st.dataframe(docs, use_container_width=True, hide_index=True)
    else:
        st.info("No documents uploaded yet.")

    q = st.text_input("Ask about uploaded documents")
    selected_doc = None
    doc_labels = {d["document_id"]: f"{d['filename']} ({d['document_id'][:8]})" for d in docs}
    if docs:
        selected_doc = st.selectbox(
            "Document filter",
            ["All"] + [d["document_id"] for d in docs],
            format_func=lambda x: "All" if x == "All" else doc_labels.get(x, x),
        )
    if q:
        hits = search(u["id"], q, document_id=None if selected_doc in (None, "All") else selected_doc)
        if not hits:
            st.info("No matching passages found in your uploaded documents.")
        for r in hits:
            st.markdown(
                f'<div class="source-card"><strong>{r["citation"]}</strong> · distance {r["distance"]:.4f}<br/>{r["text"]}</div>',
                unsafe_allow_html=True,
            )

    if docs:
        st.subheader("Manage indexed documents")
        did = st.selectbox(
            "Select document",
            [d["document_id"] for d in docs],
            key="manage_doc",
            format_func=lambda x: doc_labels.get(x, x),
        )
        c1, c2 = st.columns(2)
        with c1:
            if st.button("Delete selected document"):
                delete(u["id"], did)
                st.success("Document deleted.")
                st.rerun()
        with c2:
            if st.button("Re-index selected document"):
                res = reindex(u["id"], did)
                if res.get("status") == "success":
                    st.success(res.get("message", "Document re-indexed."))
                else:
                    st.error(res.get("message", "Re-indexing failed."))


render()
