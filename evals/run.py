"""Run the deterministic offline evaluation manifest and core tool checks."""
from __future__ import annotations

import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

try:
    from evals.benchmark import run_static_checks
except ModuleNotFoundError:
    from benchmark import run_static_checks


def run_deterministic_checks() -> dict:
    from analytics.financial import anomaly_explanations, overview, recurring
    from analytics.forecast import compare
    from database import db
    from tools import finance_tools

    results = {}
    with tempfile.TemporaryDirectory() as tmp:
        old_path = db.DB_PATH
        db.DB_PATH = os.path.join(tmp, "eval.db")
        try:
            db.init_db()
            uid_a = db.create_user("eval_alice", "hash")
            uid_b = db.create_user("eval_bob", "hash")
            rows = [
                {"date": "2026-01-01", "description": "Salary", "amount": 50000, "type": "credit", "category": "Income", "is_recurring": 1, "is_anomaly": 0},
                {"date": "2026-01-05", "description": "Netflix", "amount": -500, "type": "debit", "category": "Subscriptions", "is_recurring": 1, "is_anomaly": 0},
                {"date": "2026-02-01", "description": "Salary", "amount": 50000, "type": "credit", "category": "Income", "is_recurring": 1, "is_anomaly": 0},
                {"date": "2026-02-05", "description": "Netflix", "amount": -500, "type": "debit", "category": "Subscriptions", "is_recurring": 1, "is_anomaly": 0},
                {"date": "2026-03-01", "description": "Salary", "amount": 50000, "type": "credit", "category": "Income", "is_recurring": 1, "is_anomaly": 0},
                {"date": "2026-03-05", "description": "Netflix", "amount": -500, "type": "debit", "category": "Subscriptions", "is_recurring": 1, "is_anomaly": 0},
                {"date": "2026-04-01", "description": "Salary", "amount": 50000, "type": "credit", "category": "Income", "is_recurring": 1, "is_anomaly": 0},
                {"date": "2026-04-05", "description": "Netflix", "amount": -500, "type": "debit", "category": "Subscriptions", "is_recurring": 1, "is_anomaly": 0},
                {"date": "2026-04-10", "description": "Laptop", "amount": -60000, "type": "debit", "category": "Shopping", "is_recurring": 0, "is_anomaly": 0},
            ]
            db.insert_transactions(uid_a, rows)
            db.set_budget(uid_a, "Shopping", 10000)

            summary = finance_tools.get_transaction_summary(uid_a)
            results["totals-01"] = summary["total_spent"] == 62000.0 and summary["total_income"] == 200000.0

            budget = finance_tools.check_budget_status(uid_a, "Shopping")
            results["budget-01"] = budget["over_budget"] is True and budget["spent_this_month"] == 60000.0

            anoms = anomaly_explanations(db.get_all_transactions(uid_a))
            results["anomaly-01"] = any(a["description"] == "Laptop" for a in anoms)

            recs = recurring(db.get_all_transactions(uid_a))
            results["recurring-01"] = any(r["merchant"] == "Netflix" for r in recs)

            fc = compare(db.get_all_transactions(uid_a))
            results["forecast-01"] = fc["holdout_evaluated"] is True and "selected" in fc

            ov = overview(db.get_all_transactions(uid_b))
            results["security-01"] = ov["monthly_spending"] == 0.0 and ov["monthly_income"] == 0.0
        finally:
            db.DB_PATH = old_path

    return results


if __name__ == "__main__":
    manifest = run_static_checks()
    manifest["deterministic_checks"] = run_deterministic_checks()
    assert all(manifest["deterministic_checks"].values()), f"Eval check failed: {manifest['deterministic_checks']}"
    print(json.dumps(manifest, indent=2))
