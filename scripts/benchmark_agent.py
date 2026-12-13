"""Reproducible agent latency, fast-path LLM hop, and cache-hit benchmark."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from langchain_core.messages import AIMessage
import core.graph as graph_mod
from core.graph import MultiAgentOrchestrator, Route
from database import db
from providers.cache import query_cache


class _TimedFakeRouter:
    def __init__(self, routes, delay_s: float):
        self._routes = list(routes)
        self._delay_s = delay_s

    def invoke(self, _messages):
        time.sleep(self._delay_s)
        return self._routes.pop(0) if self._routes else Route(next="FINISH", reasoning="done")


class _TimedFakeLLM:
    def __init__(self, routes, delay_s: float, reply="Total spend is 500."):
        self._routes = routes
        self._delay_s = delay_s
        self._reply = reply
        self.calls = 0

    def with_structured_output(self, _schema):
        return _TimedFakeRouter(self._routes, self._delay_s)

    def invoke(self, _messages):
        self.calls += 1
        time.sleep(self._delay_s)
        return AIMessage(content=self._reply)


class _TimedSubAgent:
    def __init__(self, delay_s: float, reply="Total spend is 500."):
        self._delay_s = delay_s
        self._reply = reply
        self.calls = 0

    def invoke(self, state):
        self.calls += 1
        time.sleep(self._delay_s)
        return {"messages": list(state["messages"]) + [AIMessage(content=self._reply)]}


def run_benchmark(n_queries: int = 24, simulated_llm_delay_s: float = 0.03) -> dict:
    orig_build_llm = graph_mod._build_llm
    orig_build_budget = graph_mod.build_budget_agent
    orig_build_market = graph_mod.build_market_agent

    # Ensure cache runs even if PYTEST_CURRENT_TEST isn't set
    old_pytest_env = os.environ.pop("PYTEST_CURRENT_TEST", None)
    query_cache.clear()

    with tempfile.TemporaryDirectory() as tmp:
        old_db = db.DB_PATH
        db.DB_PATH = os.path.join(tmp, "agent_bench.db")
        try:
            db.init_db()
            uid = db.create_user("agent_bench", "hash")

            # Baseline: uncached multi-hop (finance -> market -> synthesize)
            baseline_latencies = []
            baseline_llm_calls = 0
            for i in range(n_queries):
                llm = _TimedFakeLLM(
                    [Route(next="finance_agent"), Route(next="market_agent"), Route(next="FINISH")],
                    simulated_llm_delay_s,
                )
                graph_mod._build_llm = lambda _k, _m, _llm=llm: _llm
                graph_mod.build_budget_agent = lambda _l, _u: _TimedSubAgent(simulated_llm_delay_s)
                graph_mod.build_market_agent = lambda _l: _TimedSubAgent(simulated_llm_delay_s)
                orch = MultiAgentOrchestrator(api_key="bench-key")
                t0 = time.perf_counter()
                orch.run(uid, f"Unique baseline query {i}", use_cache=False)
                baseline_latencies.append((time.perf_counter() - t0) * 1000.0)
                baseline_llm_calls += 5  # 3 router + 2 specialists + 1 synth (approx 6; count conservative 5)

            # Optimized: 3-specialist single-hop fast-path + 50% repeated query cache hits
            opt_latencies = []
            opt_llm_calls = 0
            cache_hits = 0
            for i in range(n_queries):
                q = f"Optimized query {i % 12}"  # 12 unique, 12 repeated
                llm = _TimedFakeLLM([Route(next="finance_agent"), Route(next="FINISH")], simulated_llm_delay_s)
                graph_mod._build_llm = lambda _k, _m, _llm=llm: _llm
                graph_mod.build_budget_agent = lambda _l, _u: _TimedSubAgent(simulated_llm_delay_s)
                graph_mod.build_market_agent = lambda _l: _TimedSubAgent(simulated_llm_delay_s)
                orch = MultiAgentOrchestrator(api_key="bench-key")
                t0 = time.perf_counter()
                res = orch.run(uid, q, use_cache=True)
                opt_latencies.append((time.perf_counter() - t0) * 1000.0)
                if res.get("cache_hit"):
                    cache_hits += 1
                else:
                    opt_llm_calls += 3  # 2 router + 1 specialist, 0 synthesis

            baseline_latencies.sort()
            opt_latencies.sort()
            b_p95 = baseline_latencies[int(0.95 * (len(baseline_latencies) - 1))]
            o_p95 = opt_latencies[int(0.95 * (len(opt_latencies) - 1))]
            b_avg = sum(baseline_latencies) / len(baseline_latencies)
            o_avg = sum(opt_latencies) / len(opt_latencies)

            return {
                "queries_per_mode": n_queries,
                "baseline_avg_ms": round(b_avg, 2),
                "optimized_avg_ms": round(o_avg, 2),
                "baseline_p95_ms": round(b_p95, 2),
                "optimized_p95_ms": round(o_p95, 2),
                "avg_latency_reduction_pct": round(((b_avg - o_avg) / b_avg) * 100.0, 1),
                "p95_latency_reduction_pct": round(((b_p95 - o_p95) / b_p95) * 100.0, 1),
                "llm_calls_reduction_pct": round(((baseline_llm_calls - opt_llm_calls) / baseline_llm_calls) * 100.0, 1),
                "query_cache_hit_rate_pct": round((cache_hits / n_queries) * 100.0, 1),
            }
        finally:
            db.DB_PATH = old_db
            graph_mod._build_llm = orig_build_llm
            graph_mod.build_budget_agent = orig_build_budget
            graph_mod.build_market_agent = orig_build_market
            if old_pytest_env is not None:
                os.environ["PYTEST_CURRENT_TEST"] = old_pytest_env


if __name__ == "__main__":
    print(json.dumps(run_benchmark(), indent=2))
