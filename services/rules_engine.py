"""Deterministic transaction categorization & flagging rule engine."""
from __future__ import annotations

import re

import pandas as pd

from database import db


def parse_nl_rule(instruction: str) -> dict:
    """Compile a natural-language rule instruction into a deterministic rule spec.
    Example: 'Categorize Swiggy under 250 as Snacks' or 'Flag Apple Store over 5000 as Shopping'."""
    text = (instruction or "").strip()
    if not text:
        raise ValueError("Rule instruction cannot be empty.")

    lowered = text.lower()
    flag_review = any(w in lowered for w in ("flag", "alert", "review", "suspicious"))

    txn_type = "any"
    if "credit" in lowered or "income" in lowered:
        txn_type = "credit"
    elif "debit" in lowered or "spend" in lowered or "expense" in lowered:
        txn_type = "debit"

    min_amt = None
    max_amt = None
    m_under = re.search(r"(?:under|below|less than|<=|<)\s*[₹$€£]?\s*(\d+(?:[.,]\d+)?)", lowered)
    if m_under:
        max_amt = float(m_under.group(1).replace(",", ""))
    m_over = re.search(r"(?:over|above|greater than|more than|>=|>)\s*[₹$€£]?\s*(\d+(?:[.,]\d+)?)", lowered)
    if m_over:
        min_amt = float(m_over.group(1).replace(",", ""))

    m_cat = re.search(r"(?:as|to|into|category)\s+['\"]?([a-zA-Z0-9 &_-]{2,40})['\"]?$", text.strip())
    target_category = m_cat.group(1).strip().title() if m_cat else ("Review" if flag_review else "Other")

    # Extract merchant pattern from keyword clues
    m_merch = re.search(
        r"(?:categorize|classify|mark|flag|when|for|merchant|matching)\s+['\"]?([a-zA-Z0-9 ._-]{2,40}?)['\"]?(?:\s+(?:under|below|over|above|as|to|into|when|less|more|greater|$))",
        lowered,
    )
    if m_merch:
        merchant_pattern = m_merch.group(1).strip()
    else:
        tokens = [
            t for t in re.findall(r"[a-zA-Z0-9_-]{3,}", lowered)
            if t not in {"always", "categorize", "classify", "mark", "flag", "under", "below", "over", "above", "than", "less", "more", "into", "category", "anything", "transactions", "charge", "charges", "review"}
        ]
        merchant_pattern = tokens[0] if tokens else ""

    if not merchant_pattern:
        raise ValueError("Could not infer a merchant keyword from the instruction. Try: 'Categorize Swiggy under 250 as Snacks'.")

    return {
        "name": text[:80],
        "merchant_pattern": merchant_pattern,
        "txn_type": txn_type,
        "min_amount": min_amt,
        "max_amount": max_amt,
        "target_category": target_category,
        "flag_review": flag_review,
    }


def apply_rules_frame(df: pd.DataFrame, rules: list[dict]) -> pd.DataFrame:
    """Vectorized application of user-defined rules onto a transaction DataFrame."""
    if df.empty or not rules:
        return df

    out = df.copy()
    desc_series = out["description"].astype(str).str.lower()
    merch_series = out.get("merchant", out["description"]).astype(str).str.lower()
    amt_series = pd.to_numeric(out["amount"], errors="coerce").abs()
    type_series = out["type"].astype(str).str.lower()

    if "is_anomaly" not in out.columns:
        out["is_anomaly"] = 0

    for rule in rules:
        if not rule.get("enabled", 1):
            continue
        pat = str(rule.get("merchant_pattern") or "").strip().lower()
        if not pat:
            continue
        mask = desc_series.str.contains(re.escape(pat), na=False) | merch_series.str.contains(re.escape(pat), na=False)
        rtype = (rule.get("txn_type") or "any").lower()
        if rtype in {"debit", "credit"}:
            mask &= type_series == rtype
        if rule.get("min_amount") is not None:
            mask &= amt_series >= float(rule["min_amount"])
        if rule.get("max_amount") is not None:
            mask &= amt_series <= float(rule["max_amount"])

        if mask.any():
            if rule.get("target_category"):
                out.loc[mask, "category"] = str(rule["target_category"])
            if rule.get("flag_review"):
                out.loc[mask, "is_anomaly"] = 1
    return out


def save_and_apply_rule(user_id: int, rule_spec: dict) -> dict:
    rule_id = db.create_rule(
        user_id,
        rule_spec["name"],
        rule_spec["merchant_pattern"],
        rule_spec["target_category"],
        txn_type=rule_spec.get("txn_type", "any"),
        min_amount=rule_spec.get("min_amount"),
        max_amount=rule_spec.get("max_amount"),
        flag_review=bool(rule_spec.get("flag_review", False)),
    )
    db.log_audit(user_id, "rule_created", "rule", str(rule_id), rule_spec)
    return {"id": rule_id, **rule_spec}
