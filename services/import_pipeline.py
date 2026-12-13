"""Vectorized CSV ingestion, validation, rule enrichment, and formula-safe export."""
from __future__ import annotations

import hashlib
import io
import os
import re

import numpy as np
import pandas as pd

from database import db
from services.rules_engine import apply_rules_frame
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


def _source_hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _parse_amount_series(series: pd.Series) -> pd.Series:
    """Vectorized currency & accounting-negative amount parser."""
    s = series.fillna("").astype(str).str.strip()
    is_paren_neg = s.str.startswith("(") & s.str.endswith(")")
    cleaned = s.str.replace(r"[^\d.\-]", "", regex=True)
    cleaned = cleaned.where(~cleaned.isin(["", "-", ".", "-."]), np.nan)
    vals = pd.to_numeric(cleaned, errors="coerce")
    return np.where(is_paren_neg & vals.notna(), -vals.abs(), vals)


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
    out["amount"] = pd.Series(_parse_amount_series(out["amount"]), index=out.index, dtype="float64")
    out["description"] = out["description"].fillna("").astype(str).str.strip()

    if "type" not in out:
        out["type"] = np.where(out["amount"].notna() & (out["amount"] < 0), "debit", "credit")
    else:
        raw_t = out["type"].fillna("").astype(str).str.strip().str.lower()
        mapped = raw_t.map(TYPE_MAP)
        fallback = np.where(
            out["amount"].notna() & (out["amount"] < 0),
            "debit",
            np.where(raw_t != "", "debit", "credit"),
        )
        out["type"] = mapped.fillna(pd.Series(fallback, index=out.index))

    # Signed amount normalization: debits negative, credits positive
    abs_amt = out["amount"].abs()
    out["amount"] = np.where(
        out["amount"].isna(),
        np.nan,
        np.where(out["type"] == "debit", -abs_amt, abs_amt),
    )

    if "category" not in out:
        out["category"] = out["description"].map(_categorize)
    else:
        cat_clean = out["category"].fillna("").astype(str).str.strip()
        needs_cat = cat_clean == ""
        out["category"] = cat_clean.where(~needs_cat, out["description"].map(_categorize))

    out["merchant"] = out["description"].str.replace(r"[\s#*]+", " ", regex=True).str.strip()
    if "currency" in out:
        ccy = out["currency"].fillna("INR").astype(str).str.strip().str.upper()
        out["currency"] = ccy.replace("", "INR")
    else:
        out["currency"] = "INR"

    # Vectorized error flagging + duplicate-in-file detection
    bad_date = out["date"].isna()
    bad_desc = out["description"] == ""
    bad_amt = out["amount"].isna()
    valid_mask = ~(bad_date | bad_desc | bad_amt)

    errors = []
    if (~valid_mask).any():
        bad_df = out.loc[~valid_mask]
        for idx in bad_df.index:
            if bad_date.loc[idx]:
                err = "invalid date"
            elif bad_desc.loc[idx]:
                err = "missing description"
            else:
                err = "invalid amount"
            errors.append({"row": int(idx) + 2, "error": err})

    valid_df = out.loc[valid_mask].copy()
    if not valid_df.empty:
        valid_df["_dedup_key"] = (
            valid_df["date"].astype(str)
            + "|"
            + valid_df["description"].str.lower()
            + "|"
            + valid_df["amount"].abs().astype(str)
            + "|"
            + valid_df["type"]
        )
        dup_mask = valid_df.duplicated(subset=["_dedup_key"], keep="first")
        if dup_mask.any():
            for idx in valid_df.loc[dup_mask].index:
                errors.append({"row": int(idx) + 2, "error": "duplicate row in file"})
        valid_df = valid_df.loc[~dup_mask].drop(columns=["_dedup_key"])

    # Apply deterministic user categorization/flagging rules
    user_rules = db.list_rules(user_id, enabled_only=True)
    if user_rules and not valid_df.empty:
        valid_df = apply_rules_frame(valid_df, user_rules)

    clean = valid_df.to_dict("records")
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
        "preview": valid_df.head(25),
    }


def commit_preview(user_id, preview, replace_existing=False):
    if preview.get("status") != "preview":
        return {"status": "error", "error": "Invalid import preview."}
    if preview.get("duplicate_import") and not replace_existing:
        return {"status": "error", "error": "This file was already imported for this account."}
    if replace_existing:
        db.clear_transactions(user_id)

    df = pd.DataFrame(preview["rows"])
    if df.empty:
        return {"status": "error", "error": "No valid rows to import."}

    # Vectorized recurring detection (count >= 2 & low amount spread <= 15%)
    debits = df[df["type"] == "debit"].copy()
    recurring_merchants: set[str] = set()
    if not debits.empty:
        debits["_mkey"] = debits["merchant"].fillna(debits["description"]).astype(str).str.lower()
        debits["_abs"] = debits["amount"].abs()
        stats = debits.groupby("_mkey")["_abs"].agg(["count", "min", "max", "mean"])
        rec = stats[(stats["count"] >= 2) & ((stats["max"] - stats["min"]) / stats["mean"].clip(lower=1.0) <= 0.15)]
        recurring_merchants = set(rec.index)

    mkeys = df["merchant"].fillna(df["description"]).astype(str).str.lower()
    df["is_recurring"] = np.where((df["type"] == "debit") & mkeys.isin(recurring_merchants), 1, 0)

    # Vectorized anomaly tagging (robust MAD + z-score >= 2.0 on debits)
    if "is_anomaly" not in df.columns:
        df["is_anomaly"] = 0
    if len(debits) >= 3:
        d_amt = debits["amount"].abs()
        mean = float(d_amt.mean())
        std = float(d_amt.std(ddof=0))
        med = float(d_amt.median())
        mad = float((d_amt - med).abs().median())
        abs_all = df["amount"].abs()
        z = (abs_all - mean) / std if std > 0 else pd.Series(0.0, index=df.index)
        mod_z = (0.6745 * (abs_all - med) / mad) if mad > 0 else pd.Series(0.0, index=df.index)
        anom_mask = (df["type"] == "debit") & ((z >= 2.0) | ((mod_z >= 3.5) & (abs_all > med * 2.0)))
        df["is_anomaly"] = np.where(anom_mask | (df["is_anomaly"] == 1), 1, 0)

    df["source"] = preview["source"]
    df["source_hash"] = preview["source_hash"]
    df["date"] = pd.to_datetime(df["date"]).dt.strftime("%Y-%m-%dT%H:%M:%S")

    records = df.to_dict("records")
    db.insert_transactions(user_id, records)
    batch = db.create_import_batch(
        user_id,
        preview["filename"],
        preview["source"],
        preview["source_hash"],
        len(records) + len(preview["errors"]),
        len(records),
        len(preview["errors"]),
    )
    db.log_audit(
        user_id,
        "csv_imported",
        "import_batch",
        str(batch),
        {"filename": preview["filename"], "loaded": len(records), "replaced": replace_existing},
    )
    return {
        "status": "success",
        "batch_id": batch,
        "transactions_loaded": len(records),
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
