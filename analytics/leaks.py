"""Silent Leak & Price-Creep Detector for recurring subscriptions and fixed bills."""
from __future__ import annotations

import pandas as pd

from analytics.financial import _expense_mask, frame


def detect_leaks(transactions, min_hike_pct: float = 5.0) -> dict:
    """Detect recurring price increases, overlapping subscriptions, and annualized cost."""
    df = frame(transactions)
    if df.empty:
        return {"price_hikes": [], "overlaps": [], "estimated_annual_savings": 0.0}

    debits = df[_expense_mask(df)].sort_values("date")
    price_hikes: list[dict] = []
    recurring_by_cat: dict[str, list[dict]] = {}

    for merchant, g in debits.groupby("merchant"):
        if len(g) < 2:
            continue
        amts = g["amount"].abs().tolist()
        first_amt = float(amts[0])
        latest_amt = float(amts[-1])
        cat = str(g["category"].iloc[-1] or "Other")
        recurring_by_cat.setdefault(cat, []).append({"merchant": merchant, "monthly_amount": latest_amt})

        if first_amt > 0 and latest_amt > first_amt:
            pct = ((latest_amt - first_amt) / first_amt) * 100.0
            # Ensure it's a persistent step-change rather than a one-time outlier spike
            if pct >= min_hike_pct and (max(amts) - min(amts)) / max(first_amt, 1.0) <= 0.60:
                delta = latest_amt - first_amt
                price_hikes.append(
                    {
                        "merchant": merchant,
                        "category": cat,
                        "previous_amount": round(first_amt, 2),
                        "latest_amount": round(latest_amt, 2),
                        "pct_increase": round(pct, 1),
                        "annualized_impact": round(delta * 12.0, 2),
                    }
                )

    # Overlapping subscriptions / services within discretionary recurring categories
    overlaps: list[dict] = []
    for cat in ("Subscriptions", "Entertainment", "Food & Dining"):
        items = recurring_by_cat.get(cat, [])
        if len(items) >= 2:
            sorted_items = sorted(items, key=lambda x: x["monthly_amount"], reverse=True)
            potential_save = sum(x["monthly_amount"] for x in sorted_items[1:]) * 12.0
            overlaps.append(
                {
                    "category": cat,
                    "merchants": [x["merchant"] for x in sorted_items],
                    "count": len(sorted_items),
                    "annual_potential_savings": round(potential_save, 2),
                }
            )

    est_savings = sum(h["annualized_impact"] for h in price_hikes) + sum(o["annual_potential_savings"] for o in overlaps)
    return {
        "price_hikes": sorted(price_hikes, key=lambda x: x["annualized_impact"], reverse=True),
        "overlaps": overlaps,
        "estimated_annual_savings": round(est_savings, 2),
    }
