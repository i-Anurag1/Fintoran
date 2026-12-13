"""
Finance Tools
=============
Thin user-scoped adapters wrapping analytics/ deterministic engines for the agent runtime.
"""
from __future__ import annotations

import datetime

from analytics.cashflow_sim import simulate_cashflow
from analytics.financial import anomaly_explanations, overview, recurring
from analytics.leaks import detect_leaks
from database import db

CATEGORY_KEYWORDS = {
    "Food & Dining": ["swiggy", "zomato", "restaurant", "starbucks", "dinner", "cafe", "dominos", "coffee day"],
    "Groceries": ["bigbasket", "grocery", "supermarket", "dmart"],
    "Subscriptions": ["netflix", "spotify", "prime", "subscription", "gym", "cult fit", "youtube premium", "gaming subscription"],
    "Transport": ["uber", "ola", "petrol", "fuel", "hp pump", "metro card"],
    "Bills & Utilities": ["electricity", "bescom", "water", "bwssb", "mobile recharge", "jio", "airtel", "broadband", "fibernet", "gas cylinder"],
    "Shopping": ["amazon", "flipkart", "myntra", "shopping", "ikea", "apple store", "laptop purchase"],
    "Rent": ["rent"],
    "Healthcare": ["pharmacy", "medical", "apollo", "hospital", "health insurance"],
    "Entertainment": ["movie", "pvr", "bookmyshow"],
    "Investments": ["sip", "mutual fund", "zerodha", "stock", "groww", "ppf"],
    "Credit Card": ["credit card bill"],
    "Education": ["udemy", "book purchase", "course"],
    "Travel": ["flight booking", "makemytrip", "hotel booking"],
    "Income": ["salary", "freelance", "credit received", "income", "interest credit", "cashback"],
}


def _categorize(description: str) -> str:
    desc = description.lower()
    for category, keywords in CATEGORY_KEYWORDS.items():
        if any(kw in desc for kw in keywords):
            return category
    return "Other"


def get_transaction_summary(user_id: int, category: str = None, current_month_only: bool = False) -> dict:
    """Returns total spend, income, and a category-wise breakdown."""
    transactions = db.get_all_transactions(user_id)

    if current_month_only and transactions:
        latest_date = max(datetime.date.fromisoformat(t["date"][:10]) for t in transactions)
        transactions = [
            t for t in transactions
            if datetime.date.fromisoformat(t["date"][:10]).year == latest_date.year
            and datetime.date.fromisoformat(t["date"][:10]).month == latest_date.month
        ]

    if category:
        transactions = [t for t in transactions if (t.get("category") or "Other").lower() == category.lower()]

    spend = {}
    total_income = 0.0
    for t in transactions:
        cat = t.get("category") or "Other"
        if t["type"] == "debit":
            spend[cat] = spend.get(cat, 0.0) + abs(t["amount"])
        else:
            total_income += abs(t["amount"])

    return {
        "period": "current_month" if current_month_only else "all_time_in_dataset",
        "total_spent": round(sum(spend.values()), 2),
        "total_income": round(total_income, 2),
        "by_category": {k: round(v, 2) for k, v in spend.items()},
        "transaction_count": len(transactions),
    }


def check_budget_status(user_id: int, category: str, monthly_limit: float = None) -> dict:
    """Compares actual spend in a category, for the current month only, against a monthly limit."""
    transactions = db.get_all_transactions(user_id)
    if not transactions:
        return {"error": "No transactions loaded yet."}

    if monthly_limit is None:
        saved = db.get_budgets(user_id)
        match = next((lim for cat, lim in saved.items() if cat.lower() == category.lower()), None)
        if match is None:
            return {"error": f"No saved budget configured for '{category}'."}
        monthly_limit = float(match)

    latest_date = max(datetime.date.fromisoformat(t["date"][:10]) for t in transactions)
    spent = sum(
        abs(t["amount"]) for t in transactions
        if t["type"] == "debit"
        and (t.get("category") or "Other").lower() == category.lower()
        and datetime.date.fromisoformat(t["date"][:10]).year == latest_date.year
        and datetime.date.fromisoformat(t["date"][:10]).month == latest_date.month
    )
    return {
        "category": category,
        "limit": monthly_limit,
        "spent_this_month": round(spent, 2),
        "remaining": round(monthly_limit - spent, 2),
        "over_budget": spent > monthly_limit,
        "pct_used": round((spent / monthly_limit) * 100, 1) if monthly_limit else 0,
    }


def forecast_month_end_balance(user_id: int, current_balance: float) -> dict:
    """Delegates month-end projection & cash-cliff risk to deterministic analytics."""
    import calendar
    transactions = db.get_all_transactions(user_id)
    if not transactions:
        return {"error": "No transactions loaded yet."}
    latest_date = max(datetime.date.fromisoformat(t["date"][:10]) for t in transactions)
    days_in_month = calendar.monthrange(latest_date.year, latest_date.month)[1]
    days_left = max(days_in_month - latest_date.day, 0)
    ov = overview(transactions, current_balance=current_balance)
    sim = simulate_cashflow(transactions, current_balance, days=30)
    return {
        "current_balance": current_balance,
        "days_left_in_month": days_left,
        "projected_month_end_balance": round(ov["projected_month_end_balance"], 2),
        "min_projected_30d_balance": sim["min_projected_balance"],
        "cash_cliff_date": sim["cash_cliff_date"],
        "safe_daily_spend": sim["safe_daily_spend"],
        "runway_months": sim["runway_months"],
    }


def check_can_afford(user_id: int, amount: float, current_balance: float) -> dict:
    """Determines whether a hypothetical purchase is affordable given the cash-flow forecast."""
    forecast = forecast_month_end_balance(user_id, current_balance)
    if "error" in forecast:
        return forecast

    balance_after = forecast["projected_month_end_balance"] - amount
    if balance_after > 0:
        verdict = "affordable"
    elif balance_after > -0.15 * current_balance:
        verdict = "tight_but_possible"
    else:
        verdict = "not_recommended"

    return {
        "purchase_amount": amount,
        "verdict": verdict,
        "informational_only": True,
        "projected_balance_before_purchase": forecast["projected_month_end_balance"],
        "projected_balance_after_purchase": round(balance_after, 2),
        "safe_daily_spend": forecast["safe_daily_spend"],
    }


def detect_spending_anomalies(user_id: int, z_threshold: float = 2.0) -> dict:
    """Delegates explainable anomaly detection to analytics.financial."""
    transactions = db.get_all_transactions(user_id)
    anoms = anomaly_explanations(transactions)
    if z_threshold != 2.0:
        filtered = [a for a in anoms if a.get("z_score", 0.0) >= z_threshold or not a.get("z_score")]
    else:
        filtered = anoms
    return {"anomalies": filtered, "count": len(filtered)}


def get_recurring_payments(user_id: int) -> dict:
    """Lists recurring payments and silent price leaks from analytics."""
    transactions = db.get_all_transactions(user_id)
    rec = recurring(transactions)
    leaks = detect_leaks(transactions)
    return {
        "recurring_payments": [{"description": r["merchant"], "amount": r["average_amount"], "occurrences": r["occurrences"]} for r in rec],
        "price_hikes": leaks["price_hikes"],
        "estimated_annual_savings": leaks["estimated_annual_savings"],
    }
