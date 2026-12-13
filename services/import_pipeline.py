from __future__ import annotations

import hashlib
import io
import os
import re
import statistics

import pandas as pd

from database import db
from tools.finance_tools import _categorize

MAX_UPLOAD_BYTES = int(os.getenv("MAX_UPLOAD_BYTES", str(10 * 1024 * 1024)))
ALIASES = {
    "date": ["date", "transaction date", "posted date", "timestamp", "txn date", "record date"],
    "description": ["description", "merchant", "payee", "narration", "details", "name", "notes"],
    "amount": ["amount", "value", "transaction amount", "amount usd", "amt"],
    "type": ["type", "transaction type", "debit/credit", "dr/cr", "flag"],
    "category": ["category", "expense category", "category name"],
    "currency": ["currency", "ccy"],
}

TYPE_MAP = {
    "credit": "credit",
    "cr": "credit",
    "income": "credit",
    "deposit": "credit",
    "refund": "credit",
    "in": "credit",
    "debit": "debit",
    "dr": "debit",
    "expense": "debit",
    "withdrawal": "debit",
    "out": "debit",
    "payment": "debit",
}


def _norm(s):
    return re.sub(r"[^a-z0-9]+", " ", str(s).lower()).strip()


def detect_columns(columns):
    normalized = {_norm(c): c for c in columns}
    out = {}
    for target, aliases in ALIASES.items():
        for alias in aliases:
            if _norm(alias) in normalized:
                out[target] = normalized[_norm(alias)]
                break
    return out


def _source_hash(data):
    return hashlib.sha256(data).hexdigest()


def _parse_amount(raw_val) -> float | None:
    s = str(raw_val or "").strip()
    if not s or s.lower() in {"nan", "none", "null"}:
        return None
    negative = s.startswith("(") and s.endswith(")")
    cleaned = re.sub(r"[^\d.\-]", "", s)
    if not cleaned or cleaned in {"-", ".", "-."}:
        return None
    try:
        val = float(cleaned)
    except ValueError:
        return None
    return -abs(val) if negative else val


def validate_and_preview(user_id, filename, data, mapping=None, source="user_upload"):
    if len(data) > MAX_UPLOAD_BYTES:
        return {"status": "error", "error": f"File exceeds {MAX_UPLOAD_BYTES // (1024 * 1024)} MB limit."}
    try:
        df = pd.read_csv(io.BytesIO(data), dtype=str, encoding="utf-8-sig")
    except UnicodeDecodeError:
        try:
            df = pd.read_csv(io.BytesIO(data), dtype=str, encoding="latin-1")
        except Exception:
            return {"status": "error", "error": "CSV encoding could not be decoded."}
    except Exception as exc:
        return {"status": "error", "error": f"CSV could not be parsed: {exc}"}

    mapping = mapping or detect_columns(df.columns)
    missing = [x for x in ("date", "description", "amount") if x not in mapping]
    if missing:
        return {
            "status": "mapping_required",
            "missing": missing,
            "columns": list(df.columns),
            "mapping": mapping,
        }

    out = pd.DataFrame(index=df.index)
    for target, source_col in mapping.items():
        if source_col and source_col in df.columns:
            out[target] = df[source_col]

    out["date"] = pd.to_datetime(out["date"], errors="coerce")
    out["amount"] = out["amount"].map(_parse_amount)
    out["description"] = out["description"].fillna("").astype(str).str.strip()

    def _resolve_type(row):
        raw_t = str(row.get("type", "") or "").strip().lower()
        if raw_t in TYPE_MAP:
            return TYPE_MAP[raw_t]
        amt = row.get("amount")
        if amt is not None and pd.notna(amt) and amt < 0:
            return "debit"
        if raw_t:
            return "debit"
        return "credit"

    if "type" not in out:
        out["type"] = out["amount"].apply(lambda x: "debit" if pd.notna(x) and x < 0 else "credit")
    else:
        out["type"] = out.apply(_resolve_type, axis=1)

    # Normalize sign: debits negative, credits positive (matches sample CSVs & convert_dataset.py)
    out["amount"] = out.apply(
        lambda r: (
            None
            if pd.isna(r["amount"])
            else (-abs(float(r["amount"])) if r["type"] == "debit" else abs(float(r["amount"])))
        ),
        axis=1,
    )

    if "category" not in out:
        out["category"] = out["description"].map(_categorize)
    else:
        out["category"] = out.apply(
            lambda r: (
                str(r["category"]).strip()
                if pd.notna(r["category"]) and str(r["category"]).strip()
                else _categorize(r["description"])
            ),
            axis=1,
        )

    out["merchant"] = out["description"].map(lambda x: re.sub(r"[\s#*]+", " ", x).strip())
    if "currency" in out:
        out["currency"] = (
            out["currency"]
            .fillna("INR")
            .astype(str)
            .str.strip()
            .replace("", "INR")
            .str.upper()
        )
    else:
        out["currency"] = "INR"

    errors = []
    clean = []
    seen = set()
    for i, row in out.iterrows():
        key = (
            str(row.date),
            row.description.lower(),
            abs(float(row.amount)) if pd.notna(row.amount) else None,
            row.type,
        )
        if pd.isna(row.date):
            errors.append({"row": i + 2, "error": "invalid date"})
            continue
        if not row.description:
            errors.append({"row": i + 2, "error": "missing description"})
            continue
        if pd.isna(row.amount):
            errors.append({"row": i + 2, "error": "invalid amount"})
            continue
        if key in seen:
            errors.append({"row": i + 2, "error": "duplicate row in file"})
            continue
        seen.add(key)
        clean.append(row.to_dict())

    digest = _source_hash(data)
    return {
        "status": "preview",
        "filename": filename,
        "source": source,
        "source_hash": digest,
        "mapping": mapping,
        "rows": clean,
        "errors": errors,
        "duplicate_import": db.has_import_hash(user_id, digest),
        "preview": pd.DataFrame(clean).head(25),
    }


def commit_preview(user_id, preview, replace_existing=False):
    if preview.get("status") != "preview":
        return {"status": "error", "error": "Invalid import preview."}
    if preview.get("duplicate_import") and not replace_existing:
        return {"status": "error", "error": "This file was already imported for this account."}
    if replace_existing:
        db.clear_transactions(user_id)

    rows = [dict(r) for r in preview["rows"]]
    by_merchant: dict[str, list[float]] = {}
    for r in rows:
        if r["type"] == "debit":
            key = (r.get("merchant") or r["description"]).lower()
            by_merchant.setdefault(key, []).append(abs(float(r["amount"])))

    recurring_merchants = set()
    for key, amts in by_merchant.items():
        if len(amts) >= 2:
            mean_amt = max(statistics.mean(amts), 1.0)
            if (max(amts) - min(amts)) / mean_amt <= 0.15:
                recurring_merchants.add(key)

    for r in rows:
        mkey = (r.get("merchant") or r["description"]).lower()
        r["is_recurring"] = int(r["type"] == "debit" and mkey in recurring_merchants)
        r["is_anomaly"] = 0
        r["source"] = preview["source"]
        r["source_hash"] = preview["source_hash"]
        r["date"] = pd.Timestamp(r["date"]).isoformat()

    db.insert_transactions(user_id, rows)
    batch = db.create_import_batch(
        user_id,
        preview["filename"],
        preview["source"],
        preview["source_hash"],
        len(rows) + len(preview["errors"]),
        len(rows),
        len(preview["errors"]),
    )
    return {
        "status": "success",
        "batch_id": batch,
        "transactions_loaded": len(rows),
        "rejected": len(preview["errors"]),
        "replaced": replace_existing,
    }


def safe_export_csv(transactions):
    """Return a UTF-8 CSV with spreadsheet formula injection neutralized."""
    df = pd.DataFrame(transactions).copy()
    if df.empty:
        return b""
    dangerous = ("=", "+", "-", "@")
    for col in df.columns:
        df[col] = df[col].map(lambda v: "'" + v if isinstance(v, str) and v.startswith(dangerous) else v)
    return df.to_csv(index=False).encode("utf-8-sig")
