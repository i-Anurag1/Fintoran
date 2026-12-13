"""Reproducible performance benchmarks for CSV ingestion and SQL pushdown queries."""
from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import time

import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from database import db
from services.import_pipeline import commit_preview, validate_and_preview


def _build_csv_bytes(n_rows: int) -> bytes:
    buf = io.StringIO()
    buf.write("date,description,amount,type,category\n")
    for i in range(n_rows):
        day = (i % 28) + 1
        mo = (i % 12) + 1
        amt = -round(100 + (i % 900) * 1.25, 2) if i % 10 != 0 else 55000.0
        typ = "debit" if amt < 0 else "credit"
        cat = "Food & Dining" if typ == "debit" else "Income"
        buf.write(f"2025-{mo:02d}-{day:02d},SWIGGY ORDER {i % 200},{amt},{typ},{cat}\n")
    return buf.getvalue().encode("utf-8")


def _legacy_iterrows_validate(data: bytes) -> int:
    df = pd.read_csv(io.BytesIO(data), dtype=str)
    df["date"] = pd.to_datetime(df["date"], errors="coerce")
    df["amount"] = pd.to_numeric(df["amount"], errors="coerce")
    seen = set()
    valid = 0
    for _, row in df.iterrows():
        key = (str(row.date), str(row.description).lower(), float(row.amount), str(row.type))
        if pd.notna(row.date) and pd.notna(row.amount) and key not in seen:
            seen.add(key)
            valid += 1
    return valid


def run_benchmarks(n_rows: int = 20000) -> dict:
    payload = _build_csv_bytes(n_rows)

    with tempfile.TemporaryDirectory() as tmp:
        old_db = db.DB_PATH
        db.DB_PATH = os.path.join(tmp, "bench.db")
        try:
            db.init_db()
            uid = db.create_user("bench_user", "hash")

            t0 = time.perf_counter()
            legacy_valid = _legacy_iterrows_validate(payload)
            legacy_ms = (time.perf_counter() - t0) * 1000.0

            t1 = time.perf_counter()
            prev = validate_and_preview(uid, "bench.csv", payload)
            vec_ms = (time.perf_counter() - t1) * 1000.0

            t2 = time.perf_counter()
            res = commit_preview(uid, prev)
            commit_ms = (time.perf_counter() - t2) * 1000.0

            # Compare full-table scan vs SQL pushdown stats + paginated page 1
            t3 = time.perf_counter()
            full_rows = db.get_all_transactions(uid)
            _ = sum(abs(r["amount"]) for r in full_rows if r["type"] == "debit")
            full_scan_ms = (time.perf_counter() - t3) * 1000.0

            t4 = time.perf_counter()
            stats = db.get_transaction_stats(uid)
            page = db.get_transactions_page(uid, limit=50, offset=0)
            pushdown_ms = (time.perf_counter() - t4) * 1000.0

            speedup_x = round(legacy_ms / max(vec_ms, 0.1), 2)
            query_reduction_pct = round(((full_scan_ms - pushdown_ms) / max(full_scan_ms, 0.1)) * 100.0, 1)

            return {
                "rows_tested": n_rows,
                "legacy_valid_count": legacy_valid,
                "vectorized_loaded_count": res["transactions_loaded"],
                "legacy_iterrows_ms": round(legacy_ms, 2),
                "vectorized_validate_ms": round(vec_ms, 2),
                "sqlite_commit_ms": round(commit_ms, 2),
                "validation_speedup_x": speedup_x,
                "vectorized_throughput_rows_per_sec": round(n_rows / max(vec_ms / 1000.0, 0.001), 1),
                "full_scan_ms": round(full_scan_ms, 2),
                "sql_pushdown_paginated_ms": round(pushdown_ms, 2),
                "query_latency_reduction_pct": query_reduction_pct,
                "stats_verified_count": stats["total_count"],
                "page_rows_returned": len(page["rows"]),
            }
        finally:
            db.DB_PATH = old_db


if __name__ == "__main__":
    print(json.dumps(run_benchmarks(), indent=2))
