"""
Multi-Agent Orchestrator (LangGraph — 3 Specialists + Fast Path + Numeric Verifier)
===================================================================================
Features:
  - 3 focused specialists: finance_agent, market_agent, document_agent
  - Single-hop synthesis bypass when 1 specialist answers cleanly
  - Reversible PII masking before external LLM inference
  - Post-synthesis deterministic numeric provenance verifier
  - TTL query caching & FinOps telemetry persisted in `agent_runs`
"""
from __future__ import annotations

import json
import os
import time
from typing import Annotated, Literal, TypedDict

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_groq import ChatGroq
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from pydantic import BaseModel, Field

from core.agents import build_budget_agent, build_document_agent, build_market_agent
from core.verifier import verify_answer_numbers
from database import db
from providers.cache import query_cache
from providers.resilience import retry_call
from security.pii_masking import mask_pii, unmask_pii

MAX_SUPERVISOR_STEPS = int(os.environ.get("MAX_SUPERVISOR_STEPS", "6"))

_configured_model = os.environ.get("GROQ_MODEL", "").strip() or "openai/gpt-oss-120b"
_configured_fallbacks = [x.strip() for x in os.environ.get("GROQ_FALLBACK_MODELS", "").split(",") if x.strip()]
MODEL_FALLBACK_CHAIN = list(
    dict.fromkeys([_configured_model, *_configured_fallbacks, "openai/gpt-oss-20b", "llama-3.3-70b-versatile"])
)
DEFAULT_MODEL = MODEL_FALLBACK_CHAIN[0]

SUPERVISOR_SYSTEM_TEMPLATE = """You are the Supervisor of a multi-agent personal financial assistant.

You have three specialist agents you can delegate to:
- finance_agent: personal transactions, saved budgets, Financial Health Score,
  walk-forward forecasts, 90-day intra-month cash-cliff simulation, affordability
  checks, explainable anomalies, silent subscription price leaks, what-if
  scenarios, and proposing budget/categorization rule actions.
- market_agent: live stock quotes, company fundamentals, risk/volatility metrics,
  analyst recommendations, SEC EDGAR filings, FRED macro indicators, and financial news.
- document_agent: hybrid retrieval over uploaded private documents with citations
  and cross-modal PDF-to-ledger reconciliation.

Route to one specialist at a time. Choose FINISH once you have the grounded evidence needed.
{memory_context}
"""


class Route(BaseModel):
    next: Literal["finance_agent", "budget_agent", "market_agent", "document_agent", "FINISH"] = Field(
        description="Which specialist to call next, or FINISH if ready to answer."
    )
    reasoning: str = Field(default="", description="One short sentence on why.")
    tool_plan: list[str] = Field(default_factory=list)


class FinalAnswerMetadata(BaseModel):
    answer_type: Literal["grounded_finance", "market_research", "document_rag", "mixed", "unavailable"]
    sources: list[str] = Field(default_factory=list)
    uncertainty: str = ""
    deterministic_data_used: bool = False
    verified_badge: str = ""
    grounding_ratio: float = 1.0


class GraphState(TypedDict):
    messages: Annotated[list, add_messages]
    next: str
    steps: int
    trace: list
    specialists_used: list
    tool_payloads: list
    proposed_actions: list
    final_metadata: dict


def _build_llm(api_key: str, model: str):
    return ChatGroq(api_key=api_key, model=model, temperature=0.2)


def _extract_agent_reply(result_messages: list, prev_len: int, agent_name: str) -> list[AIMessage]:
    """Return only clean text AIMessage summary(ies) to prevent tool-call history leakage."""
    tail = result_messages[prev_len:]
    text_replies = [
        m for m in tail
        if isinstance(m, AIMessage) and not getattr(m, "tool_calls", None) and (getattr(m, "content", "") or "").strip()
    ]
    if text_replies:
        return [AIMessage(content=text_replies[-1].content, name=agent_name)]
    if tail:
        last_content = getattr(tail[-1], "content", "") or ""
        if last_content:
            return [AIMessage(content=str(last_content), name=agent_name)]
    return [AIMessage(content=f"({agent_name} completed.)", name=agent_name)]


def _extract_tool_artifacts(result_messages: list, prev_len: int) -> tuple[list, list]:
    """Extract raw ToolMessage payloads and any HITL proposed actions from a specialist turn."""
    payloads: list = []
    actions: list = []
    for m in result_messages[prev_len:]:
        if isinstance(m, ToolMessage) or getattr(m, "type", None) == "tool":
            content = getattr(m, "content", None)
            if content is not None:
                payloads.append(content)
                if isinstance(content, str) and "proposed_action" in content:
                    try:
                        parsed = json.loads(content)
                        if isinstance(parsed, dict) and "proposed_action" in parsed:
                            actions.append(parsed["proposed_action"])
                    except Exception:
                        pass
                elif isinstance(content, dict) and "proposed_action" in content:
                    actions.append(content["proposed_action"])
    return payloads, actions


def build_graph(user_id: int, api_key: str, model: str, memory_context: str = ""):
    """Compiles a fresh supervisor graph for one request."""
    llm = _build_llm(api_key, model)
    router_llm = llm.with_structured_output(Route)

    finance_agent = build_budget_agent(llm, user_id)
    market_agent = build_market_agent(llm)
    document_agent = None

    system_prompt = SUPERVISOR_SYSTEM_TEMPLATE.format(
        memory_context=f"\n{memory_context}\n" if memory_context else ""
    )

    def supervisor_node(state: GraphState) -> dict:
        steps = state.get("steps", 0) + 1
        trace = list(state.get("trace", []))

        if steps > MAX_SUPERVISOR_STEPS:
            trace.append("Reached max supervisor steps — forcing FINISH")
            return {"next": "FINISH", "steps": steps, "trace": trace}

        try:
            route = retry_call(
                lambda: router_llm.invoke([SystemMessage(content=system_prompt)] + state["messages"]),
                attempts=int(os.environ.get("LLM_RETRY_ATTEMPTS", "2")),
                base_delay=float(os.environ.get("LLM_RETRY_BASE_DELAY", "0.5")),
            )
        except Exception:
            trace.append("Routing failed; finishing with available evidence")
            return {"next": "FINISH", "steps": steps, "trace": trace}

        target = "finance_agent" if route.next == "budget_agent" else route.next
        trace.append(f"Supervisor -> {route.next} ({route.reasoning})")
        if route.tool_plan:
            trace.append("Tool plan: " + ", ".join(route.tool_plan[:8]))
        return {"next": target, "steps": steps, "trace": trace}

    def _run_specialist(state: GraphState, agent, agent_name: str, label: str, fail_msg: str) -> dict:
        trace = list(state.get("trace", []))
        used = list(state.get("specialists_used", []))
        payloads = list(state.get("tool_payloads", []))
        actions = list(state.get("proposed_actions", []))
        try:
            result = agent.invoke({"messages": state["messages"]})
            new_messages = _extract_agent_reply(result["messages"], len(state["messages"]), agent_name)
            new_payloads, new_actions = _extract_tool_artifacts(result["messages"], len(state["messages"]))
            payloads.extend(new_payloads)
            actions.extend(new_actions)
            used.append(agent_name)
            trace.append(f"{label} handled its part")
            return {
                "messages": new_messages,
                "trace": trace,
                "specialists_used": used,
                "tool_payloads": payloads,
                "proposed_actions": actions,
            }
        except Exception:
            trace.append(f"{label} failed; no unsupported numbers were added")
            return {
                "messages": [AIMessage(content=fail_msg, name=agent_name)],
                "trace": trace,
                "specialists_used": used,
                "tool_payloads": payloads,
                "proposed_actions": actions,
            }

    def finance_node(state: GraphState) -> dict:
        return _run_specialist(
            state,
            finance_agent,
            "finance_agent",
            "Finance Agent",
            "(Finance Agent could not complete its analysis right now.)",
        )

    def market_node(state: GraphState) -> dict:
        return _run_specialist(
            state,
            market_agent,
            "market_agent",
            "Market Agent",
            "(Market Agent could not complete its analysis right now.)",
        )

    def document_node(state: GraphState) -> dict:
        nonlocal document_agent
        if document_agent is None:
            document_agent = build_document_agent(llm, user_id)
        return _run_specialist(
            state,
            document_agent,
            "document_agent",
            "Document/RAG Agent",
            "Document retrieval is unavailable right now.",
        )

    def _build_metadata(state: GraphState, answer_text: str) -> dict:
        used = state.get("specialists_used", [])
        if "document_agent" in used and len(used) == 1:
            answer_type = "document_rag"
        elif "market_agent" in used and len(used) == 1:
            answer_type = "market_research"
        elif "finance_agent" in used and len(used) == 1:
            answer_type = "grounded_finance"
        else:
            answer_type = "mixed"

        verification = verify_answer_numbers(answer_text, state.get("tool_payloads", []))
        return FinalAnswerMetadata(
            answer_type=answer_type,
            sources=list(dict.fromkeys(used)) or ["supervisor"],
            uncertainty="External data and model interpretation depend on provider freshness and availability.",
            deterministic_data_used=("finance_agent" in used or bool(state.get("tool_payloads"))),
            verified_badge=verification["badge"],
            grounding_ratio=verification["grounding_ratio"],
        ).model_dump() | {"verification": verification}

    def fast_finalize_node(state: GraphState) -> dict:
        """Single-hop fast path: skip extra synthesis LLM call when 1 specialist answered cleanly."""
        last_msg = state["messages"][-1]
        content = getattr(last_msg, "content", "") or ""
        trace = list(state.get("trace", [])) + ["Single-hop fast path (skipped redundant synthesis)"]
        meta = _build_metadata(state, content)
        trace.append(f"Numeric verifier: {meta['verified_badge']}")
        return {"trace": trace, "final_metadata": meta}

    def synthesize_node(state: GraphState) -> dict:
        synth_prompt = SystemMessage(
            content=(
                "Using the conversation and specialist results above, return one clear answer. "
                "Treat tool results as the source of truth for financial numbers. "
                "Never invent balances, totals, dates, prices, forecasts, citations, or document facts. "
                "For market information, distinguish live data, historical data, retrieved sources, and interpretation."
            )
        )
        response = retry_call(
            lambda: llm.invoke([synth_prompt] + state["messages"]),
            attempts=int(os.environ.get("LLM_RETRY_ATTEMPTS", "2")),
            base_delay=float(os.environ.get("LLM_RETRY_BASE_DELAY", "0.5")),
        )
        content = getattr(response, "content", "") or ""
        meta = _build_metadata(state, content)
        trace = list(state.get("trace", [])) + ["Synthesized final answer", f"Numeric verifier: {meta['verified_badge']}"]
        return {"messages": [response], "trace": trace, "final_metadata": meta}

    def route_decision(state: GraphState) -> str:
        nxt = state["next"]
        if nxt == "FINISH":
            used = state.get("specialists_used", [])
            last_msg = state["messages"][-1] if state.get("messages") else None
            last_text = getattr(last_msg, "content", "") or ""
            if len(used) == 1 and last_text and not last_text.startswith("("):
                return "FAST_FINALIZE"
            return "SYNTHESIZE"
        return nxt

    graph = StateGraph(GraphState)
    graph.add_node("supervisor", supervisor_node)
    graph.add_node("finance_agent", finance_node)
    graph.add_node("market_agent", market_node)
    graph.add_node("document_agent", document_node)
    graph.add_node("fast_finalize", fast_finalize_node)
    graph.add_node("synthesize", synthesize_node)

    graph.add_edge(START, "supervisor")
    graph.add_conditional_edges(
        "supervisor",
        route_decision,
        {
            "finance_agent": "finance_agent",
            "market_agent": "market_agent",
            "document_agent": "document_agent",
            "FAST_FINALIZE": "fast_finalize",
            "SYNTHESIZE": "synthesize",
        },
    )
    graph.add_edge("finance_agent", "supervisor")
    graph.add_edge("market_agent", "supervisor")
    graph.add_edge("document_agent", "supervisor")
    graph.add_edge("fast_finalize", END)
    graph.add_edge("synthesize", END)

    return graph.compile()


class MultiAgentOrchestrator:
    """Backed by the 3-specialist LangGraph supervisor with PII masking, caching, and verification."""

    def __init__(self, api_key: str = None, model: str = None):
        self.api_key = api_key or os.environ.get("GROQ_API_KEY")
        self.models_to_try = [model] if model else list(MODEL_FALLBACK_CHAIN)

    def is_configured(self) -> bool:
        return bool(self.api_key)

    def run(
        self,
        user_id: int,
        user_message: str,
        conversation_history: list = None,
        memory_context: str = "",
        *,
        use_cache: bool = True,
    ) -> dict:
        if not self.is_configured():
            return {
                "answer": (
                    "No GROQ_API_KEY configured, so the agent can't reason yet. "
                    "Set GROQ_API_KEY in your .env file or Streamlit Secrets."
                ),
                "trace": ["Agent not configured — missing API key"],
                "agent_run_id": None,
                "proposed_actions": [],
            }

        from observability.logging import Timer, event, get_logger, new_correlation_id

        logger = get_logger()
        run_id = new_correlation_id()
        start_t = time.perf_counter()

        # Check TTL query cache (keyed by user_id + ledger version + query when single-turn/stateless)
        data_ver = db.get_data_version(user_id)
        cache_key = f"q:{user_id}:{data_ver}:{user_message.strip().lower()}"
        if use_cache and not conversation_history and not os.getenv("PYTEST_CURRENT_TEST"):
            cached = query_cache.get(cache_key)
            if cached is not None:
                latency_ms = round((time.perf_counter() - start_t) * 1000.0, 2)
                try:
                    db.record_agent_run(
                        user_id,
                        correlation_id=run_id,
                        model="cache",
                        route_path="query_cache",
                        latency_ms=latency_ms,
                        llm_calls=0,
                        cache_hit=True,
                        verified_figures=cached.get("final_metadata", {}).get("verification", {}).get("verified_count", 0),
                        total_figures=cached.get("final_metadata", {}).get("verification", {}).get("total_count", 0),
                        status="ok",
                    )
                except Exception:
                    pass
                return {**cached, "cache_hit": True, "agent_run_id": run_id}

        # Mask PII across prompt inputs before external LLM calls
        pii_map: dict[str, str] = {}
        masked_query, pii_map = mask_pii(user_message, pii_map)
        masked_mem, pii_map = mask_pii(memory_context, pii_map)

        messages = []
        for turn in (conversation_history or []):
            masked_turn, pii_map = mask_pii(turn["content"], pii_map)
            if turn["role"] == "user":
                messages.append(HumanMessage(content=masked_turn))
            else:
                messages.append(AIMessage(content=masked_turn))
        messages.append(HumanMessage(content=masked_query))

        errors = []
        for model in self.models_to_try:
            try:
                with Timer(logger, "agent_run", agent_run_id=run_id, user_id=user_id, model=model):
                    event(logger, "agent_run_started", agent_run_id=run_id, user_id=user_id, model=model)
                    graph = build_graph(user_id, self.api_key, model, masked_mem)
                    final_state = graph.invoke(
                        {
                            "messages": messages,
                            "next": "",
                            "steps": 0,
                            "trace": [f'User asked: "{masked_query}"', f"Using model: {model}"],
                            "specialists_used": [],
                            "tool_payloads": [],
                            "proposed_actions": [],
                            "final_metadata": {},
                        },
                        config={"recursion_limit": (MAX_SUPERVISOR_STEPS + 1) * 4},
                    )
            except Exception as e:
                errors.append(f"{model}: {e}")
                continue

            final_message = final_state["messages"][-1]
            raw_answer = getattr(final_message, "content", None) or (
                "I reasoned through several steps but couldn't reach a final answer in time. Try rephrasing."
            )
            answer = unmask_pii(raw_answer, pii_map)
            trace = final_state.get("trace", [])
            if pii_map:
                trace = [f"PII scrubber masked {len(pii_map)} sensitive token(s) before external LLM call"] + trace
            if errors:
                trace = [f"Recovered after model fallback (tried: {', '.join(e.split(':')[0] for e in errors)})"] + trace

            latency_ms = round((time.perf_counter() - start_t) * 1000.0, 2)
            meta = final_state.get("final_metadata", {})
            ver = meta.get("verification", {})
            route_path = " -> ".join(final_state.get("specialists_used", []) or ["direct"])
            llm_calls = int(final_state.get("steps", 1)) + len(final_state.get("specialists_used", []))

            try:
                db.record_agent_run(
                    user_id,
                    correlation_id=run_id,
                    model=model,
                    route_path=route_path,
                    latency_ms=latency_ms,
                    llm_calls=llm_calls,
                    cache_hit=False,
                    verified_figures=int(ver.get("verified_count", 0)),
                    total_figures=int(ver.get("total_count", 0)),
                    status="ok",
                )
            except Exception:
                pass

            event(logger, "agent_run_completed", agent_run_id=run_id, user_id=user_id, model=model, latency_ms=latency_ms)
            result = {
                "answer": answer,
                "trace": trace,
                "agent_run_id": run_id,
                "final_metadata": meta,
                "proposed_actions": final_state.get("proposed_actions", []),
                "latency_ms": latency_ms,
                "cache_hit": False,
            }
            if use_cache and not conversation_history and not os.getenv("PYTEST_CURRENT_TEST"):
                query_cache.set(cache_key, result, ttl_seconds=180)
            return result

        return {
            "answer": (
                "The agent is unavailable right now. No model returned a usable response. "
                "Check the configured model/API settings and try again."
            ),
            "trace": ["All configured models failed; provider details were withheld from the user"],
            "agent_run_id": run_id,
            "proposed_actions": [],
            "final_metadata": {
                "answer_type": "unavailable",
                "sources": [],
                "uncertainty": "Model provider unavailable.",
                "deterministic_data_used": False,
            },
        }
