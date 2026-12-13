"""Day-by-day 90-day intra-month cash-cliff calendar simulator & Safe Daily Spend."""
from __future__ import annotations

import datetime
import statistics

import pandas as pd

from analytics.financial import _expense_mask, frame


def _infer_recurring_schedule(df: pd.DataFrame) -> tuple[list[dict], list[dict]]:
    """Infer typical day-of-month and amount for recurring bills and recurring credits."""
    bills: list[dict] = []
    credits: list[dict] = []
    if df.empty:
        return bills, credits

    debits = df[_expense_mask(df)]
    for merchant, g in debits.groupby("merchant"):
        if len(g) < 2:
            continue
        amts = g["amount"].abs().tolist()
        mean_amt = statistics.mean(amts)
        if (max(amts) - min(amts)) / max(mean_amt, 1.0) <= 0.15:
            typical_day = int(round(statistics.median(g["date"].dt.day.tolist())))
            bills.append({"merchant": merchant, "day": max(1, min(28, typical_day)), "amount": round(mean_amt, 2)})

    incomes = df[~_expense_mask(df)]
    for merchant, g in incomes.groupby("merchant"):
        if len(g) < 2:
            continue
        amts = g["amount"].abs().tolist()
        mean_amt = statistics.mean(amts)
        if (max(amts) - min(amts)) / max(mean_amt, 1.0) <= 0.25:
            typical_day = int(round(statistics.median(g["date"].dt.day.tolist())))
            credits.append({"merchant": merchant, "day": max(1, min(28, typical_day)), "amount": round(mean_amt, 2)})

    return bills, credits


def simulate_cashflow(
    transactions,
    current_balance: float,
    *,
    days: int = 60,
    extra_monthly_spend: float = 0.0,
    monthly_income_change: float = 0.0,
) -> dict:
    """Simulate day-by-day balance forward from the latest transaction date."""
    df = frame(transactions)
    if df.empty:
        return {
            "days": [],
            "min_projected_balance": float(current_balance),
            "cash_cliff_date": None,
            "end_projected_balance": float(current_balance),
            "safe_daily_spend": 0.0,
            "runway_months": 0.0,
        }

    latest_date = df["date"].max().date()
    bills, credits = _infer_recurring_schedule(df)
    rec_merchants = {b["merchant"] for b in bills}

    # Compute average daily variable (non-recurring) discretionary burn over observed period
    debits = df[_expense_mask(df)]
    variable = debits[~debits["merchant"].isin(rec_merchants)]
    span_days = max((df["date"].max() - df["date"].min()).days + 1, 30)
    # Approximate active months span
    months_observed = max(df["date"].dt.to_period("M").nunique(), 1)
    monthly_var_spend = float(variable["amount"].abs().sum()) / months_observed
    daily_var_burn = (monthly_var_spend + extra_monthly_spend) / 30.0
    daily_income_delta = monthly_income_change / 30.0

    # If no recurring income inferred, distribute average monthly credit smoothly or keep 0
    if not credits:
        incomes = df[~_expense_mask(df)]
        avg_monthly_inc = float(incomes["amount"].abs().sum()) / months_observed
        if avg_monthly_inc > 0:
            credits = [{"merchant": "Expected Income", "day": 1, "amount": round(avg_monthly_inc, 2)}]

    bal = float(current_balance)
    series = []
    min_bal = bal
    cliff_date = latest_date.isoformat()

    for step in range(1, max(1, days) + 1):
        cur_day = latest_date + datetime.timedelta(days=step)
        day_num = cur_day.day
        scheduled_in = sum(c["amount"] for c in credits if c["day"] == day_num) + daily_income_delta
        scheduled_out = sum(b["amount"] for b in bills if b["day"] == day_num)
        bal = bal + scheduled_in - scheduled_out - daily_var_burn
        if bal < min_bal:
            min_bal = bal
            cliff_date = cur_day.isoformat()
        series.append(
            {
                "date": cur_day.isoformat(),
                "projected_balance": round(bal, 2),
                "scheduled_in": round(scheduled_in, 2),
                "scheduled_bills": round(scheduled_out, 2),
                "variable_burn": round(daily_var_burn, 2),
            }
        )

    total_monthly_out = sum(b["amount"] for b in bills) + monthly_var_spend + extra_monthly_spend
    runway_months = (float(current_balance) / total_monthly_out) if total_monthly_out > 0 else 12.0

    # Safe daily discretionary spend to stay >= 0 across the simulated window
    upcoming_bills_30 = sum(s["scheduled_bills"] for s in series[:30])
    upcoming_in_30 = sum(s["scheduled_in"] for s in series[:30])
    headroom_30 = float(current_balance) + upcoming_in_30 - upcoming_bills_30
    safe_daily = max(0.0, headroom_30 / 30.0)

    return {
        "days": series,
        "min_projected_balance": round(min_bal, 2),
        "cash_cliff_date": cliff_date,
        "end_projected_balance": round(bal, 2),
        "safe_daily_spend": round(safe_daily, 2),
        "runway_months": round(runway_months, 1),
        "recurring_bills_count": len(bills),
        "monthly_fixed_bills": round(sum(b["amount"] for b in bills), 2),
    }
