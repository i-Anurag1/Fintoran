import streamlit as st

from ui.context import agent, build_copilot_context, current_user, memory, page_header

MAX_HISTORY_TURNS = 12


def render():
    page_header("AI Copilot", "Supervisor-led finance, analytics, market research, and document retrieval.")
    user = current_user()

    for turn in st.session_state.get("chat_history", []):
        with st.chat_message(turn["role"]):
            st.write(turn["content"])

    q = st.chat_input("Ask Fintoran about your finances, markets, or uploaded documents")
    if q:
        st.session_state.setdefault("chat_history", []).append({"role": "user", "content": q})
        with st.chat_message("user"):
            st.write(q)
        with st.chat_message("assistant"):
            with st.spinner("Running grounded analysis..."):
                history = st.session_state.chat_history[:-1][-MAX_HISTORY_TURNS:]
                mem_ctx = memory().get_context_string(q)
                profile_ctx = build_copilot_context(user["id"])
                combined_ctx = "\n\n".join(part for part in (profile_ctx, mem_ctx) if part)
                result = agent().run(user["id"], q, history, combined_ctx)
            st.write(result["answer"])
            st.session_state.last_trace = result.get("trace", [])
            st.session_state.last_metadata = result.get("final_metadata", {})

        st.session_state.chat_history.append({"role": "assistant", "content": result["answer"]})
        memory().add_chat_turn("user", q)
        memory().add_chat_turn("assistant", result["answer"])

    with st.expander("Run trace & provenance"):
        meta = st.session_state.get("last_metadata") or {}
        if meta:
            st.caption(
                f"Answer type: `{meta.get('answer_type', 'unknown')}` · "
                f"Deterministic data used: `{meta.get('deterministic_data_used', False)}`"
            )
            if meta.get("uncertainty"):
                st.caption(meta["uncertainty"])
        for step in st.session_state.get("last_trace", []):
            st.caption(step)


render()
