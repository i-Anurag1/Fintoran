"""Fintoran application entrypoint.

Provides a 6-workspace executive personal finance shell over deterministic
analytics, hybrid document RAG, market intelligence, and a verified 3-agent copilot.
"""
from __future__ import annotations

import os
import sys

# On Windows, preload onnxruntime before pandas/numpy so Chroma embeddings avoid DLL collisions
if sys.platform == "win32":  # pragma: no cover
    try:
        import onnxruntime  # noqa: F401
    except Exception:
        pass

import streamlit as st
from dotenv import load_dotenv

from auth import auth
from database import db
from services.import_pipeline import commit_preview, validate_and_preview
from ui.context import currency_symbol
from ui.theme import apply

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")

st.set_page_config(
    page_title="Fintoran",
    page_icon="F",
    layout="wide",
    initial_sidebar_state="auto",
)


@st.cache_resource
def _bootstrap_runtime() -> bool:
    os.makedirs(DATA_DIR, exist_ok=True)
    load_dotenv(os.path.join(BASE_DIR, ".env"))
    db.init_db()
    return True


_bootstrap_runtime()
apply()

if "user" not in st.session_state:
    st.session_state.user = None
if "chat_history" not in st.session_state:
    st.session_state.chat_history = []
if "date_window" not in st.session_state:
    st.session_state.date_window = "All Time"


def _sync_user_session(user_dict: dict) -> None:
    st.session_state.user = user_dict
    profile = db.get_user_profile(user_dict["id"])
    st.session_state.current_balance = float(profile.get("current_balance") or 25000.0)


def login_screen():
    """Render a compact, responsive authentication experience."""
    _, center, _ = st.columns([1, 1.15, 1], gap="large")
    with center:
        st.markdown('<div class="fintoran-brand fintoran-auth-brand">Fintoran</div>', unsafe_allow_html=True)
        st.markdown(
            '<div class="fintoran-auth-tagline">'
            "Auditable personal finance intelligence: deterministic cash-cliff analytics, "
            "PDF-to-ledger reconciliation, and verified multi-agent research."
            "</div>",
            unsafe_allow_html=True,
        )

        with st.container(border=True):
            login_tab, signup_tab = st.tabs(["Log in", "Create account"])

            with login_tab:
                with st.form("login", clear_on_submit=False):
                    username = st.text_input("Username", placeholder="Enter your username", autocomplete="username")
                    password = st.text_input(
                        "Password", type="password", placeholder="Enter your password", autocomplete="current-password"
                    )
                    submit = st.form_submit_button("Log in", type="primary", use_container_width=True)
                if submit:
                    r = auth.login(username, password)
                    if r["success"]:
                        _sync_user_session(r["user"])
                        st.rerun()
                    else:
                        st.error(r["message"])

            with signup_tab:
                with st.form("signup", clear_on_submit=False):
                    username = st.text_input("Username", key="su", placeholder="Choose a username", autocomplete="username")
                    password = st.text_input(
                        "Password", type="password", key="sp", placeholder="Create a password", autocomplete="new-password"
                    )
                    confirm = st.text_input(
                        "Confirm password",
                        type="password",
                        key="sc",
                        placeholder="Re-enter your password",
                        autocomplete="new-password",
                    )
                    submit = st.form_submit_button("Create account", type="primary", use_container_width=True)
                if submit:
                    if password != confirm:
                        st.error("Passwords don't match.")
                    else:
                        r = auth.signup(username, password)
                        if r["success"]:
                            _sync_user_session(r["user"])
                            st.rerun()
                        else:
                            st.error(r["message"])


if st.session_state.user is None:
    login_screen()
    st.stop()

user = st.session_state.user
if "current_balance" not in st.session_state:
    profile = db.get_user_profile(user["id"])
    st.session_state.current_balance = float(profile.get("current_balance") or 25000.0)

with st.sidebar:
    st.markdown('<div class="fintoran-brand">Fintoran</div>', unsafe_allow_html=True)
    st.caption(f"Signed in as **{user['username']}**")

    sym = currency_symbol()
    new_balance = st.number_input(
        f"Current balance ({sym.strip()})",
        min_value=0.0,
        value=float(st.session_state.current_balance),
        step=500.0,
    )
    if float(new_balance) != float(st.session_state.current_balance):
        st.session_state.current_balance = float(new_balance)
        db.update_user_balance(user["id"], float(new_balance))

    st.session_state.date_window = st.selectbox(
        "Analysis window",
        ["All Time", "Last 30D", "Last 90D", "YTD"],
        index=["All Time", "Last 30D", "Last 90D", "YTD"].index(st.session_state.get("date_window", "All Time")),
    )

    with st.expander("Quick sample data", expanded=False):
        if st.button("Load 12-month demo dataset", use_container_width=True):
            path = os.path.join(DATA_DIR, "multi_month_demo.csv")
            with open(path, "rb") as fh:
                data = fh.read()
            p = validate_and_preview(user["id"], "multi_month_demo.csv", data, source="multi_month_demo")
            if p["status"] == "preview":
                res = commit_preview(user["id"], p, replace_existing=True)
                if res.get("status") == "success":
                    st.success(f"Loaded {res['transactions_loaded']} transactions.")
                    st.rerun()
                else:
                    st.error(res.get("error", "Import failed."))
        if st.button("Load quick synthetic demo", use_container_width=True):
            path = os.path.join(DATA_DIR, "sample_transactions.csv")
            with open(path, "rb") as fh:
                data = fh.read()
            p = validate_and_preview(user["id"], "sample_transactions.csv", data, source="demo_synthetic")
            if p["status"] == "preview":
                res = commit_preview(user["id"], p, replace_existing=True)
                if res.get("status") == "success":
                    st.success(f"Loaded {res['transactions_loaded']} transactions.")
                    st.rerun()
                else:
                    st.error(res.get("error", "Import failed."))

    st.divider()
    st.caption(
        "Deterministic numbers · PII-masked LLM calls · Freshness timestamps shown per external provider."
    )
    if st.button("Log out", use_container_width=True):
        for key in ("user", "agent", "memory", "chat_history", "last_trace", "last_metadata", "current_balance", "market_active_query"):
            st.session_state.pop(key, None)
        st.rerun()

pages = {
    "Workspace": [
        st.Page("pages/overview.py", title="Command Center", default=True),
        st.Page("pages/copilot.py", title="AI Copilot"),
        st.Page("pages/transactions.py", title="Ledger & Rules"),
        st.Page("pages/planning.py", title="Planning & Forecast"),
    ],
    "Intelligence & Account": [
        st.Page("pages/market.py", title="Investments & Macro"),
        st.Page("pages/vault.py", title="Vault & Account"),
    ],
}
pg = st.navigation(pages, position="sidebar", expanded=True)
pg.run()
