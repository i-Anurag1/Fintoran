"""Cross-modal Document/Invoice/Statement <-> SQLite Ledger Reconciliation Engine."""
from __future__ import annotations

import datetime
import difflib
import re

from database import db
from rag.document_store import extract_document_pages

_DATE_RE = re.compile(r"\b(\d{4}-\d{2}-\d{2}|\d{2}[/-]\d{2}[/-]\d{4})\b")
_AMT_RE = re.compile(r"(?:[₹$€£]|INR|USD)?\s*(?<!\d)((?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d{1,2})?)(?!\d)")


def _parse_doc_date(raw: str | None) -> datetime.date | None:
    if not raw:
        return None
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%m/%d/%Y"):
        try:
            return datetime.datetime.strptime(raw, fmt).date()
        except ValueError:
            continue
    return None


def extract_line_items(pages: list[tuple[int, str]]) -> list[dict]:
    """Deterministically extract `(date, vendor, amount)` candidates from document lines."""
    items: list[dict] = []
    for page, text in pages:
        for line in str(text).splitlines():
            clean = re.sub(r"\s+", " ", line).strip()
            if len(clean) < 5:
                continue
            d_match = _DATE_RE.search(clean)
            if not d_match:
                continue
            parsed_date = _parse_doc_date(d_match.group(1))
            if not parsed_date:
                continue

            remainder = clean.replace(d_match.group(0), " ").strip()
            # Find amounts (take the last numeric amount on the line as line total)
            amt_matches = list(_AMT_RE.finditer(remainder))
            if not amt_matches:
                continue
            last_amt = amt_matches[-1]
            try:
                val = float(last_amt.group(1).replace(",", ""))
            except ValueError:
                continue
            if val <= 0 or val > 1e9:
                continue

            vendor = re.sub(r"[,;|]+", " ", remainder[: last_amt.start()]).strip(" -:")
            if not vendor:
                vendor = f"Page {page} line item"
            items.append(
                {
                    "page": page,
                    "doc_date": parsed_date.isoformat(),
                    "doc_vendor": vendor[:120],
                    "doc_amount": round(val, 2),
                }
            )
    return items


def reconcile_document(user_id: int, document_id: str, *, date_window_days: int = 3, amount_tol: float = 1.0) -> dict:
    """Match extracted document line items against the user's SQLite transactions."""
    pages = extract_document_pages(user_id, document_id)
    if not pages:
        return {"status": "error", "message": "Document not found or text unavailable.", "links": []}

    items = extract_line_items(pages)
    txns = db.get_all_transactions(user_id)
    parsed_txns = []
    for t in txns:
        try:
            td = datetime.date.fromisoformat(str(t["date"])[:10])
        except ValueError:
            continue
        parsed_txns.append({**t, "_date": td, "_abs": round(abs(float(t["amount"])), 2)})

    links: list[dict] = []
    used_txn_ids: set[int] = set()

    for item in items:
        item_date = datetime.date.fromisoformat(item["doc_date"])
        best_txn = None
        best_score = -1.0

        for t in parsed_txns:
            day_diff = abs((t["_date"] - item_date).days)
            if day_diff > date_window_days:
                continue
            amt_diff = abs(t["_abs"] - item["doc_amount"])
            if amt_diff > max(amount_tol, item["doc_amount"] * 0.01):
                continue

            sim = difflib.SequenceMatcher(
                None,
                item["doc_vendor"].lower(),
                str(t.get("merchant") or t.get("description") or "").lower(),
            ).ratio()
            score = (1.0 - day_diff / (date_window_days + 1)) * 0.4 + (1.0 - min(amt_diff, 1.0)) * 0.35 + sim * 0.25
            if score > best_score:
                best_score = score
                best_txn = t

        if best_txn is not None:
            tid = int(best_txn["id"])
            status = "potential_duplicate" if tid in used_txn_ids else "matched"
            used_txn_ids.add(tid)
            links.append(
                {
                    "transaction_id": tid,
                    "doc_vendor": item["doc_vendor"],
                    "doc_date": item["doc_date"],
                    "doc_amount": item["doc_amount"],
                    "status": status,
                    "confidence": round(min(best_score, 1.0), 2),
                    "note": f"Matched ledger #{tid} ({best_txn['description']})" if status == "matched" else f"Multiple document lines matched ledger #{tid}",
                }
            )
        else:
            links.append(
                {
                    "transaction_id": None,
                    "doc_vendor": item["doc_vendor"],
                    "doc_date": item["doc_date"],
                    "doc_amount": item["doc_amount"],
                    "status": "unmatched_doc_item",
                    "confidence": 0.0,
                    "note": f"No ledger transaction within ±{date_window_days} days for {item['doc_amount']:.2f}",
                }
            )

    db.replace_reconciliation_links(user_id, document_id, links)
    db.log_audit(user_id, "document_reconciled", "document", document_id, {"items": len(items), "matched": sum(1 for x in links if x["status"] == "matched")})

    matched = sum(1 for x in links if x["status"] == "matched")
    unmatched = sum(1 for x in links if x["status"] == "unmatched_doc_item")
    dups = sum(1 for x in links if x["status"] == "potential_duplicate")
    return {
        "status": "ok",
        "document_id": document_id,
        "total_items": len(items),
        "matched": matched,
        "unmatched": unmatched,
        "potential_duplicates": dups,
        "links": links,
    }
