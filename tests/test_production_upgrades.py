"""Tests for production upgrades: PII masking, numeric verifier, cash-cliff, leaks, rules, reconciliation & FastAPI."""
from __future__ import annotations

import pandas as pd
import pytest

from analytics import cashflow_sim, financial, forecast, leaks
from auth import auth
from core.verifier import verify_answer_numbers
from providers.cache import TTLCache
from security.pii_masking import mask_pii, unmask_pii
from services.reconciliation import extract_line_items, reconcile_document
from services.rules_engine import apply_rules_frame, parse_nl_rule, save_and_apply_rule


def test_pii_masking_and_reversible_unmasking():
    text = "Sent ₹500 to ravi.k@okicici from acct 123456789012, email ravi@test.com, phone 9876543210, PAN ABCDE1234F."
    masked, pii_map = mask_pii(text)
    assert "ravi.k@okicici" not in masked
    assert "123456789012" not in masked
    assert "ravi@test.com" not in masked
    assert "9876543210" not in masked
    assert "ABCDE1234F" not in masked
    assert unmask_pii(masked, pii_map) == text


def test_numeric_verifier_detects_grounded_vs_hallucinated():
    tool_payloads = [{"total_spent": 14500.0, "savings_rate": 42.5, "limit": 20000.0}]
    good = verify_answer_numbers("You spent ₹14,500 against a ₹20,000 budget (42.5% savings rate).", tool_payloads)
    assert good["grounding_ratio"] == 1.0
    assert good["verified_count"] == 3

    bad = verify_answer_numbers("You spent ₹99,999 and saved 81.2%.", tool_payloads)
    assert bad["grounding_ratio"] == 0.0
    assert len(bad["unverified_numbers"]) == 2


def test_cashflow_simulator_detects_intra_month_cash_cliff():
    txns = [
        {"date": "2026-01-03", "description": "RENT", "amount": -25000, "type": "debit", "merchant": "RENT"},
        {"date": "2026-02-03", "description": "RENT", "amount": -25000, "type": "debit", "merchant": "RENT"},
        {"date": "2026-01-15", "description": "SALARY", "amount": 30000, "type": "credit", "merchant": "SALARY"},
        {"date": "2026-02-15", "description": "SALARY", "amount": 30000, "type": "credit", "merchant": "SALARY"},
        {"date": "2026-02-16", "description": "GROCERY", "amount": -2000, "type": "debit", "merchant": "GROCERY"},
    ]
    sim = cashflow_sim.simulate_cashflow(txns, current_balance=10000.0, days=30)
    assert sim["min_projected_balance"] < 0
    assert sim["cash_cliff_date"] is not None
    assert sim["runway_months"] >= 0


def test_silent_leak_detector_flags_price_creep_and_overlaps():
    txns = [
        {"date": "2026-01-05", "description": "NETFLIX", "amount": -499, "type": "debit", "category": "Subscriptions", "merchant": "NETFLIX"},
        {"date": "2026-02-05", "description": "NETFLIX", "amount": -649, "type": "debit", "category": "Subscriptions", "merchant": "NETFLIX"},
        {"date": "2026-01-07", "description": "SPOTIFY", "amount": -119, "type": "debit", "category": "Subscriptions", "merchant": "SPOTIFY"},
        {"date": "2026-02-07", "description": "SPOTIFY", "amount": -149, "type": "debit", "category": "Subscriptions", "merchant": "SPOTIFY"},
    ]
    res = leaks.detect_leaks(txns)
    assert len(res["price_hikes"]) == 2
    assert res["price_hikes"][0]["pct_increase"] > 20.0
    assert len(res["overlaps"]) == 1
    assert res["estimated_annual_savings"] > 0


def test_health_score_and_proactive_alerts():
    txns = [
        {"date": "2026-02-01", "description": "SALARY", "amount": 80000, "type": "credit", "category": "Income", "merchant": "SALARY"},
        {"date": "2026-02-05", "description": "SWIGGY", "amount": -5000, "type": "debit", "category": "Food & Dining", "merchant": "SWIGGY"},
    ]
    budgets = {"Food & Dining": 4000.0}
    hs = financial.health_score(txns, budgets, current_balance=200000.0)
    assert 0 < hs["score"] <= 100
    alerts = financial.proactive_alerts(txns, budgets, current_balance=200000.0)
    assert any("budget exceeded" in a["title"].lower() for a in alerts)


def test_walk_forward_forecast_includes_holt_and_mape():
    txns = [
        {"date": f"2026-{m:02d}-10", "description": "RENT", "amount": -(10000 + m * 500), "type": "debit", "merchant": "RENT"}
        for m in range(1, 7)
    ]
    res = forecast.compare(txns)
    assert res["holdout_evaluated"] is True
    assert res["walk_forward_folds"] == 3
    assert "holt_smoothing" in res["models"]
    assert "mape" in res and "mae" in res


def test_nl_rule_compiler_and_vectorized_application(temp_db, sample_user):
    spec = parse_nl_rule("Categorize Swiggy under 300 as Snacks")
    assert spec["merchant_pattern"] == "swiggy"
    assert spec["max_amount"] == 300.0
    assert spec["target_category"] == "Snacks"

    saved = save_and_apply_rule(sample_user["id"], spec)
    df = pd.DataFrame([
        {"description": "Swiggy Order #1", "merchant": "Swiggy Order 1", "amount": -180.0, "type": "debit", "category": "Food & Dining"},
        {"description": "Swiggy Order #2", "merchant": "Swiggy Order 2", "amount": -650.0, "type": "debit", "category": "Food & Dining"},
    ])
    out = apply_rules_frame(df, [saved])
    assert out.loc[0, "category"] == "Snacks"
    assert out.loc[1, "category"] == "Food & Dining"


def test_reconciliation_engine_matches_and_flags_unmatched(temp_rag_dir, temp_db, sample_user):
    uid = sample_user["id"]
    temp_db.insert_transactions(uid, [
        {"date": "2026-03-01", "description": "ACME ELECTRIC", "amount": -1250.0, "type": "debit", "merchant": "ACME ELECTRIC"},
    ])
    doc_bytes = b"2026-03-02 ACME ELECTRIC 1250.00\n2026-03-05 MYSTERY VENDOR 4999.00\n"
    ing = temp_rag_dir.ingest(uid, "bill.txt", doc_bytes)
    doc_id = ing["document"]["document_id"]
    res = reconcile_document(uid, doc_id)
    assert res["matched"] == 1
    assert res["unmatched"] == 1
    assert len(temp_db.list_reconciliation_links(uid, doc_id)) == 2


def test_ttl_cache_tracks_hits_and_misses():
    c = TTLCache(maxsize=4)
    assert c.get("missing") is None
    c.set("k1", {"v": 1}, ttl_seconds=60)
    assert c.get("k1") == {"v": 1}
    assert c.stats()["hits"] == 1
    assert c.stats()["misses"] == 1


def test_jwt_session_token_and_password_change(temp_db, sample_user):
    tok = auth.create_session_token(sample_user)
    parsed = auth.verify_session_token(tok)
    assert parsed["id"] == sample_user["id"]
    assert auth.verify_session_token(tok + "tampered") is None

    ch = auth.change_password(sample_user["id"], "correcthorsebattery", "newstrongpassword1")
    assert ch["success"] is True
    assert auth.login("alice", "newstrongpassword1")["success"] is True


def test_fastapi_endpoints_end_to_end(temp_db):
    from fastapi.testclient import TestClient
    from api.main import app

    client = TestClient(app)
    assert client.get("/healthz").status_code == 200
    assert client.get("/api/v1/transactions").status_code == 401

    res = client.post("/api/v1/auth/signup", json={"username": "apiuser", "password": "strongpassword1"})
    assert res.status_code == 200
    token = res.json()["token"]
    headers = {"Authorization": f"Bearer {token}"}

    # Import CSV via API
    csv_bytes = b"date,description,amount,type\n2026-01-01,Salary,50000,credit\n2026-01-05,Netflix,-499,debit\n"
    imp = client.post(
        "/api/v1/transactions/import",
        headers=headers,
        files={"file": ("stmt.csv", csv_bytes, "text/csv")},
    )
    assert imp.status_code == 200
    assert imp.json()["transactions_loaded"] == 2

    # Paginated list + analytics + cash-cliff + rules + holdings + telemetry
    assert client.get("/api/v1/transactions?limit=10", headers=headers).json()["total"] == 2
    assert client.get("/api/v1/analytics/overview", headers=headers).json()["health_score"]["score"] > 0
    assert client.get("/api/v1/analytics/cash-cliff", headers=headers).status_code == 200
    assert client.post("/api/v1/budgets", headers=headers, json={"category": "Subscriptions", "monthly_limit": 1000}).status_code == 200
    assert client.post("/api/v1/rules", headers=headers, json={"instruction": "Categorize Netflix as Streaming"}).status_code == 200
    assert client.post("/api/v1/holdings", headers=headers, json={"ticker": "AAPL", "shares": 5, "avg_cost": 180.0}).status_code == 200
    assert client.get("/api/v1/telemetry/runs", headers=headers).status_code == 200
