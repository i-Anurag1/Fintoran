import streamlit as st

from database import db
from services.rules_engine import save_and_apply_rule
from ui.context import agent, build_copilot_context, current_user, memory, page_header

MAX_HISTORY_TURNS = 12

STARTER_PROMPTS = [
    "Summarize my Financial Health Score and check my 60-day cash-cliff risk.",
    "Find any silent subscription price increases or spending anomalies.",
    "Compare my current spending against my saved budgets.",
    "Check AAPL risk/volatility and summarize what my uploaded documents say.",
]


def _render_verification_badge(meta: dict) -> None:
    ver = (meta or {}).get("verification") or {}
    badge = ver.get("badge") or (meta or {}).get("verified_badge")
    if not badge:
        return
    unverified = ver.get("unverified_numbers") or []
    cls = "verified-pill-warn" if unverified else "verified-pill"
    st.markdown(f'<span class="{cls}">{badge}</span>', unsafe_allow_html=True)


def _render_proposed_actions(user_id: int, actions: list[dict], msg_idx: int) -> None:
    if not actions:
        return
    for a_idx, action in enumerate(actions):
        with st.container(border=True):
            st.markdown(f"**Proposed Action:** {action.get('summary', 'Update configuration')}")
            btn_key = f"approve_act_{msg_idx}_{a_idx}"
            if st.button("Approve & Apply", key=btn_key, type="primary"):
                if action.get("type") == "set_budget":
                    db.set_budget(user_id, action["category"], float(action["monthly_limit"]))
                    db.log_audit(user_id, "copilot_approved_budget", "budget", action["category"], action)
                    st.success(f"Budget applied for {action['category']}.")
                elif action.get("type") == "create_rule":
                    save_and_apply_rule(user_id, action["rule_spec"])
                    st.success("Categorization rule saved.")


def render():
    page_header("AI Copilot", "3-specialist supervisor with PII masking, hybrid RAG, and post-synthesis numeric verification.")
    user = current_user()

    st.caption("Suggested prompts:")
    pcols = st.columns(2)
    queued_prompt = None
    for idx, prompt_text in enumerate(STARTER_PROMPTS):
        with pcols[idx % 2]:
            if st.button(prompt_text, key=f"starter_{idx}", use_container_width=True):
                queued_prompt = prompt_text

    for idx, turn in enumerate(st.session_state.get("chat_history", [])):
        with st.chat_message(turn["role"]):
            st.write(turn["content"])
            if turn["role"] == "assistant":
                _render_verification_badge(turn.get("metadata") or {})
                _render_proposed_actions(user["id"], turn.get("proposed_actions") or [], idx)

    chat_input = st.chat_input("Ask Fintoran about your finances, markets, or uploaded documents")
    q = queued_prompt or chat_input
    if q:
        st.session_state.setdefault("chat_history", []).append({"role": "user", "content": q})
        with st.chat_message("user"):
            st.write(q)
        with st.chat_message("assistant"):
            with st.spinner("Running PII-safe grounded analysis..."):
                history = [
                    {"role": t["role"], "content": t["content"]}
                    for t in st.session_state.chat_history[:-1][-MAX_HISTORY_TURNS:]
                ]
                mem_ctx = memory().get_context_string(q)
                profile_ctx = build_copilot_context(user["id"])
                combined_ctx = "\n\n".join(part for part in (profile_ctx, mem_ctx) if part)
                result = agent().run(user["id"], q, history, combined_ctx)

            st.write(result["answer"])
            meta = result.get("final_metadata", {})
            actions = result.get("proposed_actions", [])
            _render_verification_badge(meta)
            st.session_state.last_trace = result.get("trace", [])
            st.session_state.last_metadata = meta

        st.session_state.chat_history.append(
            {
                "role": "assistant",
                "content": result["answer"],
                "metadata": meta,
                "proposed_actions": actions,
            }
        )
        memory().add_chat_turn("user", q)
        memory().add_chat_turn("assistant", result["answer"])
        if actions or queued_prompt:
            st.rerun()

    with st.expander("Reasoning, PII Scrubbing & Verification Trace"):
        meta = st.session_state.get("last_metadata") or {}
        if meta:
            st.caption(
                f"Answer type: `{meta.get('answer_type', 'unknown')}` · "
                f"Deterministic data used: `{meta.get('deterministic_data_used', False)}` · "
                f"Badge: `{meta.get('verified_badge', 'n/a')}`"
            )
            if meta.get("uncertainty"):
                st.caption(meta["uncertainty"])
        for step in st.session_state.get("last_trace", []):
            st.caption(step)


render()
