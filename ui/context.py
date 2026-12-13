from __future__ import annotations

import datetime

import streamlit as st

from analytics.financial import overview
from core.graph import MultiAgentOrchestrator
from database import db
from memory.vector_memory import ConversationMemory

CURRENCY_SYMBOLS = {
    "INR": "₹",
    "USD": "$",
    "EUR": "€",
    "GBP": "£",
    "JPY": "¥",
    "AUD": "A$",
    "CAD": "C$",
    "SGD": "S$",
}


def require_user():
    user = st.session_state.get("user")
    if not user:
        st.warning("Please log in from the Fintoran home screen.")
        st.stop()
    return user


def current_user():
    return require_user()


def user_profile():
    return db.get_user_profile(current_user()["id"])


def currency_code() -> str:
    return (user_profile().get("base_currency") or "INR").strip().upper()


def currency_symbol() -> str:
    code = currency_code()
    return CURRENCY_SYMBOLS.get(code, f"{code} ")


def fmt_money(amount: float | int | None, decimals: int = 0) -> str:
    if amount is None:
        return "—"
    sym = currency_symbol()
    val = float(amount)
    sign = "-" if val < 0 else ""
    return f"{sign}{sym}{abs(val):,.{decimals}f}"


def transactions(apply_window: bool = False) -> list[dict]:
    rows = db.get_all_transactions(current_user()["id"])
    if not apply_window or not rows:
        return rows
    window = st.session_state.get("date_window", "All Time")
    if window == "All Time":
        return rows
    latest_str = max(str(r["date"])[:10] for r in rows)
    latest_dt = datetime.date.fromisoformat(latest_str)
    if window == "Last 30D":
        cutoff = (latest_dt - datetime.timedelta(days=30)).isoformat()
    elif window == "Last 90D":
        cutoff = (latest_dt - datetime.timedelta(days=90)).isoformat()
    elif window == "YTD":
        cutoff = f"{latest_dt.year}-01-01"
    else:
        return rows
    return [r for r in rows if str(r["date"])[:10] >= cutoff]


def budgets():
    return db.get_budgets(current_user()["id"])


def agent():
    if "agent" not in st.session_state:
        st.session_state.agent = MultiAgentOrchestrator()
    return st.session_state.agent


def memory():
    uid = current_user()["id"]
    if "memory" not in st.session_state or getattr(st.session_state.memory, "user_id", None) != uid:
        st.session_state.memory = ConversationMemory(uid)
    return st.session_state.memory


def balance() -> float:
    if "current_balance" in st.session_state and st.session_state.current_balance is not None:
        return float(st.session_state.current_balance)
    return float(user_profile().get("current_balance") or 25000.0)


def build_copilot_context(user_id: int) -> str:
    profile = db.get_user_profile(user_id)
    saved_budgets = db.get_budgets(user_id)
    cur_balance = st.session_state.get("current_balance", profile.get("current_balance", 25000.0))
    lines = [
        f"Base currency: {profile.get('base_currency') or 'INR'}",
        f"Reported current balance: {float(cur_balance or 0.0):.2f}",
    ]
    if profile.get("monthly_income"):
        lines.append(f"Reported monthly income: {float(profile['monthly_income']):.2f}")
    if profile.get("financial_goals"):
        lines.append(f"User financial goals: {profile['financial_goals']}")
    if saved_budgets:
        budget_str = ", ".join(f"{cat}: {lim:.2f}" for cat, lim in sorted(saved_budgets.items()))
        lines.append(f"Configured monthly budgets: {budget_str}")
    return "Authenticated user profile context:\n" + "\n".join(lines)


def page_header(title: str, subtitle: str = ""):
    st.title(title)
    if subtitle:
        st.caption(subtitle)
