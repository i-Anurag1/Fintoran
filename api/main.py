"""Production FastAPI service exposing Fintoran's core engines + SSE Copilot streaming."""
from __future__ import annotations

import json
import os
import sys
import threading
import time
from typing import Optional

if sys.platform == "win32":  # pragma: no cover
    try:
        import onnxruntime  # noqa: F401
    except Exception:
        pass

from fastapi import Depends, FastAPI, File, Header, HTTPException, Query, UploadFile, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from analytics import cashflow_sim, financial, forecast, leaks
from auth import auth
from core.graph import MultiAgentOrchestrator
from database import db
from providers import market as market_provider
from providers.cache import provider_cache, query_cache
from rag import document_store
from services.import_pipeline import commit_preview, validate_and_preview
from services.reconciliation import reconcile_document
from services.rules_engine import parse_nl_rule, save_and_apply_rule

app = FastAPI(title="Fintoran Intelligence API", version="2.0.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=[x.strip() for x in os.getenv("CORS_ORIGINS", "http://localhost:8501").split(",") if x.strip()],
    allow_methods=["*"],
    allow_headers=["*"],
)

# Sliding-window API rate limiter per user
_API_RATE_LIMIT = int(os.getenv("API_RATE_LIMIT_PER_MIN", "120"))
_rate_buckets: dict[int, list[float]] = {}
_rate_lock = threading.Lock()


class AuthPayload(BaseModel):
    username: str = Field(min_length=3, max_length=32)
    password: str = Field(min_length=8)


class BudgetPayload(BaseModel):
    category: str
    monthly_limit: float = Field(ge=0.0)


class RulePayload(BaseModel):
    instruction: str = Field(min_length=4, max_length=200)


class HoldingPayload(BaseModel):
    ticker: str
    shares: float = Field(gt=0.0)
    avg_cost: float = Field(ge=0.0)
    notes: str = ""


class ChatPayload(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    history: list[dict] = Field(default_factory=list)


def _require_auth(authorization: Optional[str] = Header(default=None)) -> dict:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Missing bearer token")
    token = authorization.split(" ", 1)[1].strip()
    user = auth.verify_session_token(token)
    if not user:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid or expired token")

    now = time.monotonic()
    uid = int(user["id"])
    with _rate_lock:
        recent = [t for t in _rate_buckets.get(uid, []) if now - t < 60.0]
        if len(recent) >= _API_RATE_LIMIT:
            raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail="Rate limit exceeded")
        recent.append(now)
        _rate_buckets[uid] = recent
    return user


@app.get("/healthz")
def healthz():
    return {"status": "ok", "service": "fintoran-api"}


@app.get("/readyz")
def readyz():
    db.init_db()
    return {
        "status": "ready",
        "provider_cache": provider_cache.stats(),
        "query_cache": query_cache.stats(),
    }


@app.post("/api/v1/auth/signup")
def api_signup(payload: AuthPayload):
    res = auth.signup(payload.username, payload.password)
    if not res["success"]:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=res["message"])
    return res


@app.post("/api/v1/auth/login")
def api_login(payload: AuthPayload):
    res = auth.login(payload.username, payload.password)
    if not res["success"]:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=res["message"])
    return res


@app.get("/api/v1/transactions")
def api_list_transactions(
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    search: Optional[str] = None,
    category: Optional[str] = None,
    txn_type: Optional[str] = None,
    user: dict = Depends(_require_auth),
):
    return db.get_transactions_page(
        user["id"],
        limit=limit,
        offset=offset,
        search=search,
        category=category,
        txn_type=txn_type,
    )


@app.post("/api/v1/transactions/import")
async def api_import_csv(
    file: UploadFile = File(...),
    replace_existing: bool = False,
    user: dict = Depends(_require_auth),
):
    data = await file.read()
    preview = validate_and_preview(user["id"], file.filename or "upload.csv", data)
    if preview["status"] != "preview":
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=preview)
    res = commit_preview(user["id"], preview, replace_existing=replace_existing)
    if res["status"] != "success":
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=res["error"])
    return res


@app.get("/api/v1/analytics/overview")
def api_overview(user: dict = Depends(_require_auth)):
    uid = user["id"]
    txns = db.get_all_transactions(uid)
    df = financial.frame(txns)
    bdg = db.get_budgets(uid)
    bal = float(db.get_user_profile(uid).get("current_balance") or 25000.0)
    ov = financial.overview(df, bdg, bal)
    return {
        "overview": ov,
        "health_score": financial.health_score(df, bdg, bal, ov=ov),
        "alerts": financial.proactive_alerts(df, bdg, bal, db.list_reconciliation_links(uid)),
        "forecast": forecast.compare(df),
        "leaks": leaks.detect_leaks(df),
    }


@app.get("/api/v1/analytics/cash-cliff")
def api_cash_cliff(
    days: int = Query(default=60, ge=7, le=180),
    extra_monthly_spend: float = 0.0,
    monthly_income_change: float = 0.0,
    user: dict = Depends(_require_auth),
):
    uid = user["id"]
    txns = db.get_all_transactions(uid)
    bal = float(db.get_user_profile(uid).get("current_balance") or 25000.0)
    return cashflow_sim.simulate_cashflow(
        txns,
        bal,
        days=days,
        extra_monthly_spend=extra_monthly_spend,
        monthly_income_change=monthly_income_change,
    )


@app.get("/api/v1/budgets")
def api_get_budgets(user: dict = Depends(_require_auth)):
    return {"budgets": db.get_budgets(user["id"])}


@app.post("/api/v1/budgets")
def api_set_budget(payload: BudgetPayload, user: dict = Depends(_require_auth)):
    db.set_budget(user["id"], payload.category, payload.monthly_limit)
    return {"status": "ok", "budgets": db.get_budgets(user["id"])}


@app.get("/api/v1/rules")
def api_get_rules(user: dict = Depends(_require_auth)):
    return {"rules": db.list_rules(user["id"])}


@app.post("/api/v1/rules")
def api_create_rule(payload: RulePayload, user: dict = Depends(_require_auth)):
    try:
        spec = parse_nl_rule(payload.instruction)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    return {"status": "ok", "rule": save_and_apply_rule(user["id"], spec)}


@app.get("/api/v1/holdings")
def api_get_holdings(user: dict = Depends(_require_auth)):
    return {"holdings": db.list_holdings(user["id"])}


@app.post("/api/v1/holdings")
def api_upsert_holding(payload: HoldingPayload, user: dict = Depends(_require_auth)):
    db.upsert_holding(user["id"], payload.ticker, payload.shares, payload.avg_cost, payload.notes)
    return {"status": "ok", "holdings": db.list_holdings(user["id"])}


@app.post("/api/v1/documents/{document_id}/reconcile")
def api_reconcile_document(document_id: str, user: dict = Depends(_require_auth)):
    res = reconcile_document(user["id"], document_id)
    if res["status"] != "ok":
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=res["message"])
    return res


@app.get("/api/v1/market/{ticker}")
def api_market_research(ticker: str, period: str = "1y", fred_series: str = "CPIAUCSL", user: dict = Depends(_require_auth)):
    return market_provider.fetch_research_bundle(ticker, period, fred_series)


@app.post("/api/v1/copilot/chat")
def api_copilot_chat(payload: ChatPayload, user: dict = Depends(_require_auth)):
    orch = MultiAgentOrchestrator()
    return orch.run(user["id"], payload.message, payload.history)


@app.post("/api/v1/copilot/stream")
def api_copilot_stream(payload: ChatPayload, user: dict = Depends(_require_auth)):
    orch = MultiAgentOrchestrator()

    def _gen():
        yield f"data: {json.dumps({'event': 'started'})}\n\n"
        res = orch.run(user["id"], payload.message, payload.history)
        answer = res.get("answer", "")
        words = answer.split(" ")
        for i in range(0, len(words), 6):
            chunk = " ".join(words[i : i + 6]) + (" " if i + 6 < len(words) else "")
            yield f"data: {json.dumps({'event': 'token', 'text': chunk})}\n\n"
        yield f"data: {json.dumps({'event': 'done', 'metadata': res.get('final_metadata', {}), 'trace': res.get('trace', [])})}\n\n"

    return StreamingResponse(_gen(), media_type="text/event-stream")


@app.get("/api/v1/telemetry/runs")
def api_telemetry_runs(user: dict = Depends(_require_auth)):
    return {
        "runs": db.list_agent_runs(user["id"]),
        "provider_cache": provider_cache.stats(),
        "query_cache": query_cache.stats(),
    }
