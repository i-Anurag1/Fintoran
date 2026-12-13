import streamlit as st

from ui.context import memory, page_header


def render():
    page_header("Memory", "User-controlled conversation memory with bounded retrieval.")
    mem = memory()
    st.metric("Stored memory items", mem.collection.count())

    with st.form("add_preference_form", clear_on_submit=True):
        pref = st.text_input("Save a long-term financial preference or goal", placeholder="e.g., Keep dining out under 4,000/month")
        if st.form_submit_button("Save preference", type="primary") and pref.strip():
            mem.add_preference(pref.strip())
            st.success("Preference saved to your persistent memory.")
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


render()
