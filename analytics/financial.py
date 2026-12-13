"""Single source of truth for deterministic financial metrics, anomalies, health score & alerts."""
from __future__ import annotations

import statistics

import pandas as pd


def frame(transactions):
    if isinstance(transactions, pd.DataFrame):
        if transactions.empty:
            return pd.DataFrame(columns=["date", "description", "amount", "type", "category", "merchant"])
        if pd.api.types.is_datetime64_any_dtype(transactions.get("date")) and pd.api.types.is_numeric_dtype(transactions.get("amount")):
            return transactions
    df = pd.DataFrame(transactions)
    if df.empty:
        return pd.DataFrame(columns=["date", "description", "amount", "type", "category", "merchant"])
    df["date"] = pd.to_datetime(df["date"], errors="coerce")
    df["amount"] = pd.to_numeric(df["amount"], errors="coerce")
    df["type"] = df["type"].astype(str).str.lower()
    df["category"] = df.get("category", pd.Series("Other", index=df.index)).fillna("Other")
    df["merchant"] = df.get("merchant", df["description"]).fillna(df["description"])
    return df.dropna(subset=["date", "amount"])


def _expense_mask(df):
    return df["type"].eq("debit") | (df["amount"] < 0)


def recurring(data):
    df = data if isinstance(data, pd.DataFrame) else frame(data)
    if df.empty:
        return []
    e = df[_expense_mask(df)]
    out = []
    for merchant, g in e.groupby("merchant"):
        if len(g) < 2:
            continue
        amounts = g["amount"].abs().tolist()
        spread = (max(amounts) - min(amounts)) / max(statistics.mean(amounts), 1)
        if spread <= 0.15:
            out.append(
                {
                    "merchant": merchant,
                    "occurrences": len(g),
                    "average_amount": round(statistics.mean(amounts), 2),
                    "last_date": g["date"].max().date().isoformat(),
                }
            )
    return sorted(out, key=lambda x: x["average_amount"], reverse=True)


def anomaly_explanations(transactions):
    df = frame(transactions)
    e = df[_expense_mask(df)]
    if len(e) < 3:
        return []

    amounts = e.amount.abs()
    mean = float(amounts.mean())
    std = float(amounts.std(ddof=0))
    median = float(amounts.median())
    mad = float((amounts - median).abs().median())
    out = []
    merchant_counts = e.groupby("merchant").size()

    for idx, row in e.iterrows():
        reasons = []
        abs_amt = float(abs(row.amount))
        z = 0.0 if std == 0 else (abs_amt - mean) / std
        mod_z = 0.0 if mad == 0 else 0.6745 * (abs_amt - median) / mad

        if z >= 2.0:
            reasons.append(f"amount is {z:.1f} standard deviations above your spending mean")
        elif mod_z >= 3.5 and abs_amt > median * 2.0:
            reasons.append(f"amount is {abs_amt / max(median, 1.0):.1f}x your typical median spend")

        merchant_count = int(merchant_counts.get(row.merchant, 0))
        if len(e) >= 15:
            if merchant_count == 1 and abs_amt > median * 1.5:
                reasons.append("new one-off merchant with above-median spend")
            elif merchant_count < max(2, int(len(e) * 0.05)) and abs_amt > median * 2.0:
                reasons.append("low-frequency merchant with elevated amount")

        if merchant_count >= 3:
            merchant_amounts = e.loc[e.merchant == row.merchant, "amount"].abs()
            merchant_mean = float(merchant_amounts.mean())
            if merchant_mean and abs(abs_amt - merchant_mean) / merchant_mean > 0.25:
                reasons.append("amount deviates materially from this merchant's recurring pattern")

        ts = pd.to_datetime(row.date, errors="coerce")
        if pd.notna(ts) and len(e) >= 14:
            weekday_counts = e.date.dt.dayofweek.value_counts()
            if int(weekday_counts.get(ts.dayofweek, 0)) <= 1 and abs_amt > median * 1.5:
                reasons.append("unusual weekday combined with elevated amount")

        if reasons:
            raw_id = row.get("id", idx)
            txn_id = int(raw_id) if pd.notna(raw_id) else int(idx)
            out.append(
                {
                    "transaction_id": txn_id,
                    "date": row.date.date().isoformat(),
                    "description": row.description,
                    "amount": abs_amt,
                    "z_score": round(z, 2),
                    "reasons": reasons,
                }
            )
    return out


def overview(transactions, budgets=None, current_balance=0.0):
    df = frame(transactions)
    if df.empty:
        return {
            "balance": float(current_balance),
            "monthly_income": 0.0,
            "monthly_spending": 0.0,
            "savings_rate": 0.0,
            "mom_change_pct": None,
            "top_categories": {},
            "recurring_payments": [],
            "anomaly_count": 0,
            "budget_utilization": 0.0,
            "projected_month_end_balance": float(current_balance),
            "recent_transactions": [],
            "data_as_of": None,
        }

    latest = df.date.max()
    month = latest.to_period("M")
    cur = df[df.date.dt.to_period("M") == month]
    prev = df[df.date.dt.to_period("M") == (month - 1)]

    income = cur.loc[~_expense_mask(cur), "amount"].abs().sum()
    spending = cur.loc[_expense_mask(cur), "amount"].abs().sum()
    prev_spend = prev.loc[_expense_mask(prev), "amount"].abs().sum()
    mom = None if prev_spend == 0 else (spending - prev_spend) / prev_spend * 100

    cat = (
        cur.loc[_expense_mask(cur)]
        .groupby("category")
        .amount.apply(lambda s: float(s.abs().sum()))
        .sort_values(ascending=False)
    )
    bt = sum((budgets or {}).values())
    util = 0 if bt <= 0 else min(100, spending / bt * 100)

    cur_debits = cur.loc[_expense_mask(cur)]
    if "is_recurring" in cur_debits.columns:
        variable_spend = cur_debits.loc[cur_debits["is_recurring"].fillna(0) == 0, "amount"].abs().sum()
        run_rate_base = variable_spend if variable_spend > 0 else spending
    else:
        run_rate_base = spending

    projected = float(current_balance) - (run_rate_base / max(latest.day, 1)) * max(
        latest.days_in_month - latest.day, 0
    )

    computed_anoms = anomaly_explanations(df)
    flagged_db = int(df.get("is_anomaly", pd.Series(dtype=int)).fillna(0).sum())

    return {
        "balance": float(current_balance),
        "monthly_income": float(income),
        "monthly_spending": float(spending),
        "savings_rate": float((income - spending) / income * 100 if income else 0),
        "mom_change_pct": mom,
        "top_categories": {k: float(v) for k, v in cat.head(6).items()},
        "recurring_payments": recurring(df),
        "anomaly_count": max(flagged_db, len(computed_anoms)),
        "budget_utilization": float(util),
        "projected_month_end_balance": float(projected),
        "recent_transactions": df.sort_values("date", ascending=False).head(8).to_dict("records"),
        "data_as_of": latest.date().isoformat(),
    }


def health_score(transactions, budgets=None, current_balance=0.0, *, ov: dict | None = None) -> dict:
    """Compute a deterministic 0-100 Financial Health Score across 5 pillars."""
    df = frame(transactions)
    ov = ov or overview(df, budgets, current_balance)
    if ov["data_as_of"] is None:
        return {"score": 0, "grade": "N/A", "components": {}, "summary": "Load transactions to compute your Financial Health Score."}

    # 1. Savings Rate (30 pts): >=30% full marks
    sr = max(0.0, ov["savings_rate"])
    savings_pts = min(30.0, (sr / 30.0) * 30.0)

    # 2. Emergency Runway (25 pts): >=6 months of spending covered by current balance
    monthly_spend = max(ov["monthly_spending"], 1.0)
    runway_months = float(current_balance) / monthly_spend if ov["monthly_spending"] > 0 else 6.0
    runway_pts = min(25.0, (runway_months / 6.0) * 25.0)

    # 3. Budget Adherence (20 pts): <=100% full marks, decays above 100%
    if budgets:
        latest = df.date.max().to_period("M")
        cur = df[df.date.dt.to_period("M") == latest]
        spent_by_cat = cur[_expense_mask(cur)].groupby("category").amount.apply(lambda s: float(s.abs().sum())).to_dict()
        over_count = sum(1 for c, lim in budgets.items() if lim > 0 and spent_by_cat.get(c, 0.0) > lim)
        budget_pts = max(0.0, 20.0 * (1.0 - over_count / max(len(budgets), 1)))
    else:
        budget_pts = 12.0  # neutral baseline when no budgets configured

    # 4. Fixed-Cost Ratio (15 pts): recurring share <=40% of income is healthy
    rec_total = sum(r["average_amount"] for r in ov["recurring_payments"])
    income = max(ov["monthly_income"], monthly_spend, 1.0)
    fixed_ratio = rec_total / income
    fixed_pts = max(0.0, min(15.0, 15.0 * (1.0 - max(0.0, fixed_ratio - 0.35) / 0.45)))

    # 5. Anomaly / Stability (10 pts)
    anom_pts = max(0.0, 10.0 - min(ov["anomaly_count"], 5) * 2.0)

    total = round(savings_pts + runway_pts + budget_pts + fixed_pts + anom_pts)
    grade = "A" if total >= 85 else ("B" if total >= 70 else ("C" if total >= 55 else "D"))
    return {
        "score": int(total),
        "grade": grade,
        "runway_months": round(runway_months, 1),
        "components": {
            "Savings Rate (30)": round(savings_pts, 1),
            "Emergency Runway (25)": round(runway_pts, 1),
            "Budget Discipline (20)": round(budget_pts, 1),
            "Fixed Cost Ratio (15)": round(fixed_pts, 1),
            "Spending Stability (10)": round(anom_pts, 1),
        },
        "summary": f"Grade {grade} ({total}/100) · {runway_months:.1f} months cash runway at current monthly spend.",
    }


def proactive_alerts(transactions, budgets=None, current_balance=0.0, recon_links=None) -> list[dict]:
    """Generate prioritized deterministic action alerts across budgets, leaks, anomalies, and reconciliation."""
    alerts: list[dict] = []
    df = frame(transactions)
    if df.empty:
        return alerts

    # 1. Budget pace / breach alerts
    if budgets:
        latest_ts = df.date.max()
        latest_p = latest_ts.to_period("M")
        cur = df[df.date.dt.to_period("M") == latest_p]
        spent = cur[_expense_mask(cur)].groupby("category").amount.apply(lambda s: float(s.abs().sum())).to_dict()
        month_progress = latest_ts.day / max(latest_ts.days_in_month, 1)
        for cat, lim in budgets.items():
            if lim <= 0:
                continue
            s = spent.get(cat, 0.0)
            pct = s / lim
            if pct >= 1.0:
                alerts.append({"severity": "high", "title": f"{cat} budget exceeded", "detail": f"Spent {s:,.0f} against limit {lim:,.0f} ({pct*100:.0f}%)."})
            elif pct >= 0.85 or (month_progress > 0.15 and pct > month_progress + 0.25):
                alerts.append({"severity": "medium", "title": f"{cat} spending pace warning", "detail": f"{pct*100:.0f}% of budget used at day {latest_ts.day} of month."})

    # 2. Silent leak / price-creep alerts
    from analytics.leaks import detect_leaks
    leaks = detect_leaks(df)
    for hike in leaks.get("price_hikes", [])[:2]:
        alerts.append({
            "severity": "medium",
            "title": f"Price increase: {hike['merchant']}",
            "detail": f"Up {hike['pct_increase']:.1f}% ({hike['previous_amount']:,.0f} → {hike['latest_amount']:,.0f}; +{hike['annualized_impact']:,.0f}/yr).",
        })

    # 3. Cash-cliff warning
    from analytics.cashflow_sim import simulate_cashflow
    sim = simulate_cashflow(df, current_balance, days=30)
    if sim.get("min_projected_balance", 0.0) < 0:
        alerts.append({
            "severity": "high",
            "title": "Intra-month cash-cliff detected",
            "detail": f"Projected balance dips to {sim['min_projected_balance']:,.0f} around {sim['cash_cliff_date']}.",
        })

    # 4. Reconciliation alerts
    if recon_links:
        unmatched = [r for r in recon_links if r.get("status") == "unmatched_doc_item"]
        if unmatched:
            alerts.append({
                "severity": "medium",
                "title": f"{len(unmatched)} unmatched document line item(s)",
                "detail": "Uploaded document charges do not match any recorded bank transaction.",
            })

    return alerts


def spending_trend(transactions, frequency="M"):
    df = frame(transactions)
    e = df[_expense_mask(df)].copy()
    if e.empty:
        return pd.DataFrame(columns=["period", "spending"])
    e["period"] = e.date.dt.to_period(frequency).astype(str)
    return e.groupby("period").amount.apply(lambda s: float(s.abs().sum())).reset_index(name="spending")


def category_trends(transactions):
    df = frame(transactions)
    e = df[_expense_mask(df)].copy()
    if e.empty:
        return pd.DataFrame(columns=["period", "category", "spending"])
    e["period"] = e.date.dt.to_period("M").astype(str)
    return e.groupby(["period", "category"]).amount.apply(lambda s: float(s.abs().sum())).reset_index(name="spending")


def merchant_concentration(transactions, top_n=10):
    df = frame(transactions)
    e = df[_expense_mask(df)]
    vals = e.groupby("merchant").amount.apply(lambda s: float(s.abs().sum())).sort_values(ascending=False).head(top_n)
    total = float(e.amount.abs().sum())
    return {"merchants": dict(vals), "top_n_share_pct": float(vals.sum() / total * 100 if total else 0)}


def percentile_outliers(transactions, percentile=0.95):
    df = frame(transactions)
    e = df[_expense_mask(df)]
    if len(e) < 4:
        return []
    threshold = float(e.amount.abs().quantile(percentile))
    return e[e.amount.abs() >= threshold].sort_values("amount").to_dict("records")


def scenario(transactions, current_balance, monthly_extra_spend=0.0, monthly_income_change=0.0):
    base = overview(transactions, current_balance=current_balance)["projected_month_end_balance"]
    return {
        "base_projected_balance": base,
        "scenario_projected_balance": base + monthly_income_change - monthly_extra_spend,
        "monthly_extra_spend": monthly_extra_spend,
        "monthly_income_change": monthly_income_change,
    }


def income_vs_expense(transactions):
    df = frame(transactions)
    if df.empty:
        return pd.DataFrame(columns=["period", "income", "expense", "net_cash_flow"])
    df["period"] = df.date.dt.to_period("M").astype(str)
    income = df.loc[~_expense_mask(df)].groupby("period").amount.sum()
    expense = df.loc[_expense_mask(df)].groupby("period").amount.apply(lambda x: x.abs().sum())
    periods = sorted(set(income.index) | set(expense.index))
    return pd.DataFrame(
        [
            {
                "period": p,
                "income": float(income.get(p, 0)),
                "expense": float(expense.get(p, 0)),
                "net_cash_flow": float(income.get(p, 0) - expense.get(p, 0)),
            }
            for p in periods
        ]
    )


def seasonal_spending_patterns(transactions):
    df = frame(transactions)
    if df.empty:
        return pd.DataFrame(columns=["month", "average_spending"])
    e = df[_expense_mask(df)].copy()
    if e.empty:
        return pd.DataFrame(columns=["month", "average_spending"])
    e["month"] = e.date.dt.month
    out = e.groupby("month").amount.apply(lambda s: float(s.abs().mean())).reset_index(name="average_spending")
    return out.sort_values("month")


def rolling_spending_average(transactions, window=7):
    df = frame(transactions)
    if df.empty:
        return pd.DataFrame(columns=["date", "spending", "rolling_average"])
    e = df[_expense_mask(df)].copy()
    if e.empty:
        return pd.DataFrame(columns=["date", "spending", "rolling_average"])
    daily = (
        e.groupby(e.date.dt.floor("D"))
        .amount.apply(lambda s: float(s.abs().sum()))
        .rename("spending")
        .reset_index()
    )
    daily["rolling_average"] = daily["spending"].rolling(window, min_periods=1).mean()
    return daily
