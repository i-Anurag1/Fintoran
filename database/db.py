"""SQLite / SQLAlchemy-compatible repository layer with user-scoped data isolation."""
from __future__ import annotations

import json
import os
import sqlite3
import threading
from contextlib import contextmanager
from typing import Iterable

_DEFAULT_DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "financial_agent.db")
DB_PATH = os.environ.get("DB_PATH", _DEFAULT_DB_PATH)
_lock = threading.RLock()
_initialized_paths: set[str] = set()

_SCHEMA = [
    """CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT UNIQUE NOT NULL,
        password_hash TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    )""",
    """CREATE TABLE IF NOT EXISTS transactions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        date TEXT NOT NULL,
        description TEXT NOT NULL,
        amount REAL NOT NULL,
        type TEXT NOT NULL,
        category TEXT,
        is_recurring INTEGER DEFAULT 0,
        is_anomaly INTEGER DEFAULT 0,
        merchant TEXT,
        currency TEXT DEFAULT 'INR',
        source TEXT,
        source_hash TEXT,
        imported_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
    )""",
    """CREATE TABLE IF NOT EXISTS budgets (
        user_id INTEGER NOT NULL,
        category TEXT NOT NULL,
        monthly_limit REAL NOT NULL,
        updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (user_id, category),
        FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
    )""",
    """CREATE TABLE IF NOT EXISTS import_batches (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        filename TEXT,
        source TEXT,
        source_hash TEXT,
        row_count INTEGER NOT NULL DEFAULT 0,
        accepted_count INTEGER NOT NULL DEFAULT 0,
        rejected_count INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
    )""",
    """CREATE TABLE IF NOT EXISTS documents (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        document_id TEXT NOT NULL,
        filename TEXT NOT NULL,
        content_hash TEXT NOT NULL,
        mime_type TEXT,
        source TEXT DEFAULT 'user_upload',
        page_count INTEGER DEFAULT 0,
        chunk_count INTEGER DEFAULT 0,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(user_id, content_hash),
        UNIQUE(user_id, document_id),
        FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
    )""",
    """CREATE TABLE IF NOT EXISTS user_profiles (
        user_id INTEGER PRIMARY KEY,
        base_currency TEXT NOT NULL DEFAULT 'INR',
        monthly_income REAL,
        financial_goals TEXT,
        current_balance REAL NOT NULL DEFAULT 25000.0,
        updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
    )""",
    """CREATE TABLE IF NOT EXISTS rules (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        name TEXT NOT NULL,
        merchant_pattern TEXT NOT NULL,
        txn_type TEXT DEFAULT 'any',
        min_amount REAL,
        max_amount REAL,
        target_category TEXT NOT NULL,
        flag_review INTEGER NOT NULL DEFAULT 0,
        enabled INTEGER NOT NULL DEFAULT 1,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
    )""",
    """CREATE TABLE IF NOT EXISTS holdings (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        ticker TEXT NOT NULL,
        shares REAL NOT NULL,
        avg_cost REAL NOT NULL,
        notes TEXT,
        updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(user_id, ticker),
        FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
    )""",
    """CREATE TABLE IF NOT EXISTS reconciliation_links (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        document_id TEXT NOT NULL,
        transaction_id INTEGER,
        doc_vendor TEXT,
        doc_date TEXT,
        doc_amount REAL,
        status TEXT NOT NULL,
        confidence REAL NOT NULL DEFAULT 0.0,
        note TEXT,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
    )""",
    """CREATE TABLE IF NOT EXISTS agent_runs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        correlation_id TEXT,
        user_id INTEGER NOT NULL,
        model TEXT,
        route_path TEXT,
        latency_ms REAL DEFAULT 0.0,
        llm_calls INTEGER DEFAULT 0,
        cache_hit INTEGER DEFAULT 0,
        verified_figures INTEGER DEFAULT 0,
        total_figures INTEGER DEFAULT 0,
        status TEXT DEFAULT 'ok',
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
    )""",
    """CREATE TABLE IF NOT EXISTS audit_logs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER,
        action TEXT NOT NULL,
        entity_type TEXT,
        entity_id TEXT,
        details TEXT,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    )""",
]

_INDEXES = [
    "CREATE INDEX IF NOT EXISTS idx_txn_user_date ON transactions(user_id, date)",
    "CREATE INDEX IF NOT EXISTS idx_txn_user_type_date ON transactions(user_id, type, date)",
    "CREATE INDEX IF NOT EXISTS idx_txn_user_category ON transactions(user_id, category)",
    "CREATE INDEX IF NOT EXISTS idx_txn_user_merchant ON transactions(user_id, merchant)",
    "CREATE INDEX IF NOT EXISTS idx_txn_user_source_hash ON transactions(user_id, source_hash)",
    "CREATE INDEX IF NOT EXISTS idx_import_user_created ON import_batches(user_id, created_at)",
    "CREATE INDEX IF NOT EXISTS idx_docs_user_created ON documents(user_id, created_at)",
    "CREATE INDEX IF NOT EXISTS idx_rules_user ON rules(user_id, enabled)",
    "CREATE INDEX IF NOT EXISTS idx_holdings_user ON holdings(user_id, ticker)",
    "CREATE INDEX IF NOT EXISTS idx_recon_user_doc ON reconciliation_links(user_id, document_id)",
    "CREATE INDEX IF NOT EXISTS idx_runs_user_created ON agent_runs(user_id, created_at)",
    "CREATE INDEX IF NOT EXISTS idx_audit_user_created ON audit_logs(user_id, created_at)",
]


def get_database_url() -> str:
    env_url = os.environ.get("DATABASE_URL", "").strip()
    if env_url:
        return env_url
    return f"sqlite:///{os.path.abspath(DB_PATH)}"


def get_sqlalchemy_engine():
    """Return a SQLAlchemy 2.0 Engine for DATABASE_URL (PostgreSQL or SQLite)."""
    from sqlalchemy import create_engine

    url = get_database_url()
    connect_args = {"check_same_thread": False} if url.startswith("sqlite") else {}
    return create_engine(url, future=True, pool_pre_ping=True, connect_args=connect_args)


def _migrate_columns(conn: sqlite3.Connection) -> None:
    migrations = {
        "transactions": {
            "merchant": "TEXT",
            "currency": "TEXT DEFAULT 'INR'",
            "source": "TEXT",
            "source_hash": "TEXT",
            "imported_at": "TEXT",
        },
        "budgets": {"updated_at": "TEXT"},
        "user_profiles": {"current_balance": "REAL NOT NULL DEFAULT 25000.0"},
    }
    for table, columns in migrations.items():
        existing = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        for name, spec in columns.items():
            if name not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {spec}")
    conn.execute("UPDATE transactions SET imported_at = COALESCE(imported_at, CURRENT_TIMESTAMP) WHERE imported_at IS NULL")
    conn.execute("UPDATE budgets SET updated_at = COALESCE(updated_at, CURRENT_TIMESTAMP) WHERE updated_at IS NULL")
    conn.execute("INSERT OR IGNORE INTO user_profiles(user_id) SELECT id FROM users")


def _ensure_initialized(conn: sqlite3.Connection, db_abs_path: str, *, force: bool = False) -> None:
    with _lock:
        if not force and db_abs_path in _initialized_paths and os.path.exists(db_abs_path):
            return
        conn.execute("PRAGMA journal_mode = WAL")
        for statement in _SCHEMA:
            conn.execute(statement)
        _migrate_columns(conn)
        for statement in _INDEXES:
            conn.execute(statement)
        conn.commit()
        _initialized_paths.add(db_abs_path)


def get_connection() -> sqlite3.Connection:
    db_abs_path = os.path.abspath(DB_PATH)
    os.makedirs(os.path.dirname(db_abs_path) or ".", exist_ok=True)
    conn = sqlite3.connect(db_abs_path, timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 30000")
    _ensure_initialized(conn, db_abs_path)
    return conn


def init_db() -> None:
    db_abs_path = os.path.abspath(DB_PATH)
    os.makedirs(os.path.dirname(db_abs_path) or ".", exist_ok=True)
    conn = sqlite3.connect(db_abs_path, timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 30000")
    try:
        _ensure_initialized(conn, db_abs_path, force=True)
    finally:
        conn.close()


@contextmanager
def transaction():
    conn = get_connection()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


# Audit logs

def log_audit(user_id: int | None, action: str, entity_type: str = "", entity_id: str = "", details: dict | str | None = None) -> None:
    payload = json.dumps(details, default=str) if isinstance(details, dict) else (str(details) if details else None)
    with transaction() as conn:
        conn.execute(
            "INSERT INTO audit_logs(user_id, action, entity_type, entity_id, details) VALUES(?,?,?,?,?)",
            (user_id, action, entity_type, str(entity_id) if entity_id else None, payload),
        )


def list_audit_logs(user_id: int, limit: int = 50) -> list[dict]:
    with transaction() as conn:
        rows = conn.execute(
            "SELECT * FROM audit_logs WHERE user_id = ? ORDER BY id DESC LIMIT ?",
            (user_id, limit),
        ).fetchall()
        return [dict(r) for r in rows]


# Users

def create_user(username: str, password_hash: str) -> int:
    with transaction() as conn:
        cur = conn.execute("INSERT INTO users (username, password_hash) VALUES (?, ?)", (username, password_hash))
        user_id = int(cur.lastrowid)
        conn.execute("INSERT OR IGNORE INTO user_profiles(user_id) VALUES (?)", (user_id,))
        conn.execute(
            "INSERT INTO audit_logs(user_id, action, entity_type, entity_id) VALUES(?,?,?,?)",
            (user_id, "user_created", "user", str(user_id)),
        )
        return user_id


def get_user_by_username(username: str):
    with transaction() as conn:
        row = conn.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
        return dict(row) if row else None


def get_user_by_id(user_id: int):
    with transaction() as conn:
        row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        return dict(row) if row else None


def update_user_password(user_id: int, password_hash: str) -> bool:
    with transaction() as conn:
        cur = conn.execute("UPDATE users SET password_hash = ? WHERE id = ?", (password_hash, user_id))
        return cur.rowcount == 1


def delete_user(user_id: int) -> bool:
    with transaction() as conn:
        cur = conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
        return cur.rowcount == 1


# Transactions

def clear_transactions(user_id: int):
    with transaction() as conn:
        conn.execute("DELETE FROM transactions WHERE user_id = ?", (user_id,))
        conn.execute("DELETE FROM import_batches WHERE user_id = ?", (user_id,))
        conn.execute("DELETE FROM reconciliation_links WHERE user_id = ?", (user_id,))


def insert_transactions(user_id: int, rows: Iterable[dict]):
    rows = list(rows)
    if not rows:
        return
    prepared = []
    for raw in rows:
        row = dict(raw)
        row["user_id"] = user_id
        row.setdefault("merchant", row.get("description", ""))
        row.setdefault("category", "Other")
        row.setdefault("currency", "INR")
        row.setdefault("source", "unknown")
        row.setdefault("source_hash", None)
        row.setdefault("is_recurring", 0)
        row.setdefault("is_anomaly", 0)
        prepared.append(row)
    with transaction() as conn:
        conn.executemany(
            """INSERT INTO transactions
            (user_id,date,description,amount,type,category,is_recurring,is_anomaly,merchant,currency,source,source_hash)
            VALUES (:user_id,:date,:description,:amount,:type,:category,:is_recurring,:is_anomaly,:merchant,:currency,:source,:source_hash)""",
            prepared,
        )


def get_all_transactions(user_id: int):
    with transaction() as conn:
        rows = conn.execute("SELECT * FROM transactions WHERE user_id = ? ORDER BY date, id", (user_id,)).fetchall()
        return [dict(r) for r in rows]


def get_transactions_page(
    user_id: int,
    *,
    limit: int = 50,
    offset: int = 0,
    search: str | None = None,
    category: str | None = None,
    txn_type: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    sort_by: str = "date",
    descending: bool = True,
) -> dict:
    """Server-side filtered & paginated transaction query for large ledgers."""
    allowed_sort = {"date": "date", "amount": "ABS(amount)", "merchant": "merchant", "category": "category", "id": "id"}
    order_col = allowed_sort.get(sort_by, "date")
    order_dir = "DESC" if descending else "ASC"

    where = ["user_id = ?"]
    args: list = [user_id]
    if search:
        where.append("(LOWER(description) LIKE ? OR LOWER(COALESCE(merchant,'')) LIKE ?)")
        like = f"%{search.lower().strip()}%"
        args.extend([like, like])
    if category and category != "All":
        where.append("category = ?")
        args.append(category)
    if txn_type and txn_type != "All":
        where.append("type = ?")
        args.append(txn_type)
    if start_date:
        where.append("substr(date, 1, 10) >= ?")
        args.append(start_date[:10])
    if end_date:
        where.append("substr(date, 1, 10) <= ?")
        args.append(end_date[:10])

    where_sql = " AND ".join(where)
    with transaction() as conn:
        total = conn.execute(f"SELECT COUNT(*) FROM transactions WHERE {where_sql}", args).fetchone()[0]
        rows = conn.execute(
            f"SELECT * FROM transactions WHERE {where_sql} ORDER BY {order_col} {order_dir}, id {order_dir} LIMIT ? OFFSET ?",
            [*args, max(1, limit), max(0, offset)],
        ).fetchall()
        return {"rows": [dict(r) for r in rows], "total": int(total)}


def get_transaction_stats(user_id: int, start_date: str | None = None, end_date: str | None = None) -> dict:
    """SQL pushdown summary avoiding loading full tables into Python."""
    where = ["user_id = ?"]
    args: list = [user_id]
    if start_date:
        where.append("substr(date, 1, 10) >= ?")
        args.append(start_date[:10])
    if end_date:
        where.append("substr(date, 1, 10) <= ?")
        args.append(end_date[:10])
    where_sql = " AND ".join(where)
    with transaction() as conn:
        row = conn.execute(
            f"""SELECT
                COUNT(*) AS total_count,
                COALESCE(SUM(CASE WHEN type='credit' THEN ABS(amount) ELSE 0 END), 0) AS total_income,
                COALESCE(SUM(CASE WHEN type='debit' OR amount < 0 THEN ABS(amount) ELSE 0 END), 0) AS total_expense,
                MAX(substr(date, 1, 10)) AS latest_date,
                MIN(substr(date, 1, 10)) AS earliest_date
            FROM transactions WHERE {where_sql}""",
            args,
        ).fetchone()
        return dict(row) if row else {}


def update_transaction_category(user_id: int, transaction_id: int, category: str) -> bool:
    with transaction() as conn:
        cur = conn.execute("UPDATE transactions SET category = ? WHERE id = ? AND user_id = ?", (category, transaction_id, user_id))
        return cur.rowcount == 1


def delete_transaction(user_id: int, transaction_id: int) -> bool:
    with transaction() as conn:
        cur = conn.execute("DELETE FROM transactions WHERE id = ? AND user_id = ?", (transaction_id, user_id))
        return cur.rowcount == 1


def get_data_version(user_id: int) -> str:
    """Lightweight cache-invalidation fingerprint for a user's ledger & budgets."""
    with transaction() as conn:
        t = conn.execute("SELECT COUNT(*), COALESCE(MAX(id),0) FROM transactions WHERE user_id=?", (user_id,)).fetchone()
        b = conn.execute("SELECT COUNT(*), COALESCE(MAX(updated_at),'') FROM budgets WHERE user_id=?", (user_id,)).fetchone()
        r = conn.execute("SELECT COUNT(*), COALESCE(MAX(id),0) FROM rules WHERE user_id=?", (user_id,)).fetchone()
        return f"t:{t[0]}:{t[1]}|b:{b[0]}:{b[1]}|r:{r[0]}:{r[1]}"


# Budgets

def set_budget(user_id: int, category: str, limit: float):
    with transaction() as conn:
        conn.execute(
            """INSERT INTO budgets(user_id,category,monthly_limit) VALUES(?,?,?)
            ON CONFLICT(user_id,category) DO UPDATE SET monthly_limit=excluded.monthly_limit, updated_at=CURRENT_TIMESTAMP""",
            (user_id, category, limit),
        )


def delete_budget(user_id: int, category: str) -> bool:
    with transaction() as conn:
        cur = conn.execute("DELETE FROM budgets WHERE user_id = ? AND category = ?", (user_id, category))
        return cur.rowcount == 1


def get_budgets(user_id: int):
    with transaction() as conn:
        rows = conn.execute("SELECT * FROM budgets WHERE user_id = ?", (user_id,)).fetchall()
        return {r["category"]: r["monthly_limit"] for r in rows}


# Rules

def create_rule(
    user_id: int,
    name: str,
    merchant_pattern: str,
    target_category: str,
    *,
    txn_type: str = "any",
    min_amount: float | None = None,
    max_amount: float | None = None,
    flag_review: bool = False,
) -> int:
    with transaction() as conn:
        cur = conn.execute(
            """INSERT INTO rules(user_id, name, merchant_pattern, txn_type, min_amount, max_amount, target_category, flag_review)
            VALUES(?,?,?,?,?,?,?,?)""",
            (user_id, name, merchant_pattern, txn_type, min_amount, max_amount, target_category, int(flag_review)),
        )
        return int(cur.lastrowid)


def list_rules(user_id: int, enabled_only: bool = False) -> list[dict]:
    sql = "SELECT * FROM rules WHERE user_id = ?"
    if enabled_only:
        sql += " AND enabled = 1"
    sql += " ORDER BY id DESC"
    with transaction() as conn:
        return [dict(r) for r in conn.execute(sql, (user_id,)).fetchall()]


def delete_rule(user_id: int, rule_id: int) -> bool:
    with transaction() as conn:
        cur = conn.execute("DELETE FROM rules WHERE id = ? AND user_id = ?", (rule_id, user_id))
        return cur.rowcount == 1


# Holdings / Portfolio

def upsert_holding(user_id: int, ticker: str, shares: float, avg_cost: float, notes: str = "") -> None:
    sym = ticker.strip().upper()
    with transaction() as conn:
        conn.execute(
            """INSERT INTO holdings(user_id, ticker, shares, avg_cost, notes)
            VALUES(?,?,?,?,?)
            ON CONFLICT(user_id, ticker) DO UPDATE SET
                shares=excluded.shares,
                avg_cost=excluded.avg_cost,
                notes=excluded.notes,
                updated_at=CURRENT_TIMESTAMP""",
            (user_id, sym, float(shares), float(avg_cost), notes.strip()),
        )


def list_holdings(user_id: int) -> list[dict]:
    with transaction() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM holdings WHERE user_id = ? ORDER BY ticker", (user_id,)).fetchall()]


def delete_holding(user_id: int, ticker: str) -> bool:
    with transaction() as conn:
        cur = conn.execute("DELETE FROM holdings WHERE user_id = ? AND ticker = ?", (user_id, ticker.strip().upper()))
        return cur.rowcount == 1


# Reconciliation links

def replace_reconciliation_links(user_id: int, document_id: str, links: list[dict]) -> None:
    with transaction() as conn:
        conn.execute("DELETE FROM reconciliation_links WHERE user_id = ? AND document_id = ?", (user_id, document_id))
        if links:
            prepared = [{**item, "user_id": user_id, "document_id": document_id} for item in links]
            conn.executemany(
                """INSERT INTO reconciliation_links
                (user_id, document_id, transaction_id, doc_vendor, doc_date, doc_amount, status, confidence, note)
                VALUES(:user_id, :document_id, :transaction_id, :doc_vendor, :doc_date, :doc_amount, :status, :confidence, :note)""",
                prepared,
            )


def list_reconciliation_links(user_id: int, document_id: str | None = None) -> list[dict]:
    sql = "SELECT * FROM reconciliation_links WHERE user_id = ?"
    args: list = [user_id]
    if document_id:
        sql += " AND document_id = ?"
        args.append(document_id)
    sql += " ORDER BY id DESC"
    with transaction() as conn:
        return [dict(r) for r in conn.execute(sql, args).fetchall()]


# Agent runs / FinOps telemetry

def record_agent_run(
    user_id: int,
    *,
    correlation_id: str | None,
    model: str,
    route_path: str,
    latency_ms: float,
    llm_calls: int,
    cache_hit: bool,
    verified_figures: int,
    total_figures: int,
    status: str = "ok",
) -> int:
    with transaction() as conn:
        cur = conn.execute(
            """INSERT INTO agent_runs
            (correlation_id, user_id, model, route_path, latency_ms, llm_calls, cache_hit, verified_figures, total_figures, status)
            VALUES(?,?,?,?,?,?,?,?,?,?)""",
            (
                correlation_id,
                user_id,
                model,
                route_path,
                round(float(latency_ms), 2),
                int(llm_calls),
                int(bool(cache_hit)),
                int(verified_figures),
                int(total_figures),
                status,
            ),
        )
        return int(cur.lastrowid)


def list_agent_runs(user_id: int, limit: int = 50) -> list[dict]:
    with transaction() as conn:
        return [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM agent_runs WHERE user_id = ? ORDER BY id DESC LIMIT ?", (user_id, limit)
            ).fetchall()
        ]


# Imports & Documents

def create_import_batch(user_id: int, filename: str, source: str, source_hash: str, row_count: int, accepted_count: int, rejected_count: int) -> int:
    with transaction() as conn:
        cur = conn.execute(
            "INSERT INTO import_batches(user_id,filename,source,source_hash,row_count,accepted_count,rejected_count) VALUES(?,?,?,?,?,?,?)",
            (user_id, filename, source, source_hash, row_count, accepted_count, rejected_count),
        )
        return int(cur.lastrowid)


def has_import_hash(user_id: int, source_hash: str) -> bool:
    with transaction() as conn:
        return bool(conn.execute("SELECT 1 FROM import_batches WHERE user_id=? AND source_hash=? LIMIT 1", (user_id, source_hash)).fetchone())


def list_import_batches(user_id: int):
    with transaction() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM import_batches WHERE user_id=? ORDER BY created_at DESC", (user_id,)).fetchall()]


def upsert_document(user_id: int, document_id: str, filename: str, content_hash: str, mime_type: str, page_count: int, chunk_count: int):
    with transaction() as conn:
        conn.execute(
            """INSERT INTO documents(user_id,document_id,filename,content_hash,mime_type,page_count,chunk_count)
            VALUES(?,?,?,?,?,?,?)
            ON CONFLICT(user_id,content_hash) DO UPDATE SET filename=excluded.filename,mime_type=excluded.mime_type,page_count=excluded.page_count,chunk_count=excluded.chunk_count,updated_at=CURRENT_TIMESTAMP""",
            (user_id, document_id, filename, content_hash, mime_type, page_count, chunk_count),
        )


def get_documents(user_id: int):
    with transaction() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM documents WHERE user_id=? ORDER BY created_at DESC", (user_id,)).fetchall()]


def delete_document_record(user_id: int, document_id: str) -> bool:
    with transaction() as conn:
        cur = conn.execute("DELETE FROM documents WHERE user_id=? AND document_id=?", (user_id, document_id))
        return cur.rowcount == 1


def reset_user_data(user_id: int) -> None:
    with transaction() as conn:
        for tbl in ("transactions", "budgets", "import_batches", "documents", "rules", "holdings", "reconciliation_links", "agent_runs", "user_profiles"):
            conn.execute(f"DELETE FROM {tbl} WHERE user_id=?", (user_id,))
        conn.execute("INSERT OR IGNORE INTO user_profiles(user_id) VALUES(?)", (user_id,))


def get_user_profile(user_id: int):
    with transaction() as conn:
        row = conn.execute("SELECT * FROM user_profiles WHERE user_id=?", (user_id,)).fetchone()
        return dict(row) if row else {
            "user_id": user_id,
            "base_currency": "INR",
            "monthly_income": None,
            "financial_goals": None,
            "current_balance": 25000.0,
        }


def update_user_profile(user_id: int, base_currency="INR", monthly_income=None, financial_goals=None, current_balance=None):
    with transaction() as conn:
        existing = conn.execute("SELECT current_balance FROM user_profiles WHERE user_id=?", (user_id,)).fetchone()
        balance_val = (
            float(current_balance)
            if current_balance is not None
            else (float(existing["current_balance"]) if existing and existing["current_balance"] is not None else 25000.0)
        )
        conn.execute(
            """INSERT INTO user_profiles(user_id,base_currency,monthly_income,financial_goals,current_balance)
            VALUES(?,?,?,?,?)
            ON CONFLICT(user_id) DO UPDATE SET
                base_currency=excluded.base_currency,
                monthly_income=excluded.monthly_income,
                financial_goals=excluded.financial_goals,
                current_balance=excluded.current_balance,
                updated_at=CURRENT_TIMESTAMP""",
            (user_id, base_currency, monthly_income, financial_goals, balance_val),
        )


def update_user_balance(user_id: int, current_balance: float) -> None:
    with transaction() as conn:
        conn.execute(
            """INSERT INTO user_profiles(user_id, current_balance) VALUES(?, ?)
            ON CONFLICT(user_id) DO UPDATE SET current_balance=excluded.current_balance, updated_at=CURRENT_TIMESTAMP""",
            (user_id, float(current_balance)),
        )
