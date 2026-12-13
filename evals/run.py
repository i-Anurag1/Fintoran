"""Run offline evaluation suite measuring grounding, forecast accuracy, reconciliation, RAG & security."""
from __future__ import annotations

import json
import os
import sys
import tempfile

if sys.platform == "win32":
    try:
        import onnxruntime  # noqa: F401
    except Exception:
        pass

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

try:
    from evals.benchmark import run_static_checks
except ModuleNotFoundError:
    from benchmark import run_static_checks


def run_deterministic_evals() -> dict:
    from analytics.cashflow_sim import simulate_cashflow
    from analytics.financial import anomaly_explanations, health_score, overview
    from analytics.forecast import compare
    from analytics.leaks import detect_leaks
    from core.verifier import verify_answer_numbers
    from database import db
    from security.pii_masking import mask_pii, unmask_pii
    from services.import_pipeline import commit_preview, validate_and_preview
    from services.reconciliation import reconcile_document
    from tools import finance_tools

    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    demo_csv = os.path.join(root, "data", "multi_month_demo.csv")
    metrics = {}

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        old_db = db.DB_PATH
        db.DB_PATH = os.path.join(tmp, "eval.db")
        try:
            db.init_db()
            uid_a = db.create_user("eval_alice", "hash")
            uid_b = db.create_user("eval_bob", "hash")

            with open(demo_csv, "rb") as fh:
                prev = validate_and_preview(uid_a, "multi_month_demo.csv", fh.read(), source="eval")
            assert prev["status"] == "preview"
            commit_res = commit_preview(uid_a, prev)
            assert commit_res["status"] == "success"

            txns_a = db.get_all_transactions(uid_a)
            db.set_budget(uid_a, "Shopping", 2000)

            # 1. Deterministic totals, budget, health score, cash-cliff, silent leaks
            summary = finance_tools.get_transaction_summary(uid_a)
            budget = finance_tools.check_budget_status(uid_a, "Shopping")
            hs = health_score(txns_a, db.get_budgets(uid_a), 50000.0)
            sim = simulate_cashflow(txns_a, 50000.0, days=60)
            leaks = detect_leaks(txns_a)
            anoms = anomaly_explanations(txns_a)

            # 2. Walk-forward forecast improvement vs naive
            fc = compare(txns_a)
            naive_mape = fc["mape"]["naive"]
            best_mape = fc["mape"][fc["selected"]]
            mape_improvement_pct = round(((naive_mape - best_mape) / naive_mape) * 100.0, 1) if naive_mape > 0 else 0.0

            # 3. Numeric provenance verifier check (grounded vs hallucinated)
            grounded_text = f"Your monthly spending was ₹{summary['total_spent']:,.2f} and income was ₹{summary['total_income']:,.2f}."
            hallucinated_text = "Your monthly spending was ₹777,123.45 and balance is ₹312,456.78."
            v_ok = verify_answer_numbers(grounded_text, [summary])
            v_bad = verify_answer_numbers(hallucinated_text, [summary])

            # 4. PII masking accuracy
            sample_pii = "Pay ravi.sharma@okicici for acct 4111222233334444 or email john@example.com phone 9876543210."
            masked, pii_map = mask_pii(sample_pii)
            pii_redacted = all(tok not in masked for tok in ("ravi.sharma@okicici", "4111222233334444", "john@example.com", "9876543210"))
            pii_restored = unmask_pii(masked, pii_map) == sample_pii

            # 5. Cross-modal PDF/Text reconciliation precision/recall
            import rag.document_store as ds
            old_priv = ds.PRIVATE_DOC_DIR
            old_chroma = os.environ.get("CHROMA_DOCUMENTS_DIR")
            ds.PRIVATE_DOC_DIR = os.path.join(tmp, "priv")
            os.environ["CHROMA_DOCUMENTS_DIR"] = os.path.join(tmp, "doc_chroma")
            try:
                # Pick 2 known transactions + 1 unmatched line
                t1, t2 = txns_a[0], txns_a[1]
                doc_bytes = (
                    f"{str(t1['date'])[:10]} {t1['description']} {abs(t1['amount']):.2f}\n"
                    f"{str(t2['date'])[:10]} {t2['description']} {abs(t2['amount']):.2f}\n"
                    "2026-03-27 UNKNOWN MYSTERY CHARGE 9999.00\n"
                ).encode("utf-8")
                ing = ds.ingest(uid_a, "statement_check.txt", doc_bytes)
                recon = reconcile_document(uid_a, ing["document"]["document_id"])
                recon_ok = recon["matched"] == 2 and recon["unmatched"] == 1

                # Hybrid RAG retrieval test
                hits_a = ds.search(uid_a, "UNKNOWN MYSTERY CHARGE 9999")
                hits_b = ds.search(uid_b, "UNKNOWN MYSTERY CHARGE 9999")
                rag_ok = len(hits_a) >= 1 and "9999.00" in hits_a[0]["text"] and len(hits_b) == 0
            finally:
                ds.PRIVATE_DOC_DIR = old_priv
                if old_chroma is None:
                    os.environ.pop("CHROMA_DOCUMENTS_DIR", None)
                else:
                    os.environ["CHROMA_DOCUMENTS_DIR"] = old_chroma

            # 6. User isolation check
            ov_b = overview(db.get_all_transactions(uid_b))

            metrics = {
                "totals_check": summary["transaction_count"] == len(txns_a) and summary["total_spent"] > 0,
                "budget_check": "over_budget" in budget,
                "health_score_check": 0 < hs["score"] <= 100,
                "cashcliff_check": sim["runway_months"] > 0 and sim["safe_daily_spend"] >= 0,
                "silent_leaks_detected": len(leaks["price_hikes"]) >= 2,
                "anomalies_detected": len(anoms) >= 1,
                "forecast_selected_model": fc["selected"],
                "forecast_naive_mape_pct": naive_mape,
                "forecast_selected_mape_pct": best_mape,
                "forecast_mape_improvement_pct": mape_improvement_pct,
                "numeric_verifier_grounded_ratio": v_ok["grounding_ratio"],
                "numeric_verifier_caught_hallucination": v_bad["grounding_ratio"] == 0.0,
                "pii_redaction_and_restore": pii_redacted and pii_restored,
                "reconciliation_exact_3_of_3": recon_ok,
                "hybrid_rag_and_isolation": rag_ok,
                "cross_user_isolation": ov_b["monthly_spending"] == 0.0 and ov_b["monthly_income"] == 0.0,
            }
        finally:
            db.DB_PATH = old_db

    return metrics


if __name__ == "__main__":
    manifest = run_static_checks()
    results = run_deterministic_evals()
    manifest["eval_results"] = results
    assert results["totals_check"]
    assert results["budget_check"]
    assert results["health_score_check"]
    assert results["cashcliff_check"]
    assert results["silent_leaks_detected"]
    assert results["anomalies_detected"]
    assert results["numeric_verifier_grounded_ratio"] == 1.0
    assert results["numeric_verifier_caught_hallucination"]
    assert results["pii_redaction_and_restore"]
    assert results["reconciliation_exact_3_of_3"]
    assert results["hybrid_rag_and_isolation"]
    assert results["cross_user_isolation"]
    print(json.dumps(manifest, indent=2))
