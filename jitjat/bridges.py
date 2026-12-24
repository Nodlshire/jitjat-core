"""JITJAT Framework Bridges (Hermes, LangGraph, CrewAI).

Dependency-light adapters with zero hard imports of third-party agent
frameworks at module load time. All bridges enforce the <=350-token
Michelangelo ceiling and wire execution outcomes back into the 4 Bounded
Plasticity Laws.
"""

from __future__ import annotations

import hashlib
import time
from typing import Any, Callable, Dict, List, Optional

from .engine import MICHELANGELO_MAX_TOKENS, JitJatEngine
from .plasticity import record_outcome


class HermesJitJatBridge:
    """Turn-level hook bridge for Hermes Agent runtimes."""

    def __init__(
        self,
        db_path: str = "jitjat_cortex.db",
        use_qubo: bool = False,
        max_tokens: int = MICHELANGELO_MAX_TOKENS,
    ) -> None:
        self.db_path = db_path
        self.use_qubo = use_qubo
        self.max_tokens = min(int(max_tokens), MICHELANGELO_MAX_TOKENS)

    def before_turn(self, task_prompt: str, max_hops: int = 3) -> Dict[str, Any]:
        """Hydrate a <=350-token capsule before an agent turn."""
        engine = JitJatEngine(self.db_path)
        try:
            return engine.query_capsule(
                query_terms=task_prompt,
                max_hops=max_hops,
                max_tokens=self.max_tokens,
                use_qubo=self.use_qubo,
                record_access=True,
            )
        finally:
            engine.close()

    def after_tool(
        self,
        pathway_key: str,
        outcome_class: str = "VERIFIED_PASS",
        reason: str = "",
    ) -> Dict[str, Any]:
        """Record tool execution telemetry into bounded plasticity state."""
        return record_outcome(
            db_path=self.db_path,
            pathway_key=pathway_key,
            outcome_class=outcome_class,
            reason=reason,
        )

    def register_guardrail(
        self,
        symbol: str,
        rule_text: str,
        entity_key: Optional[str] = None,
    ) -> str:
        """Pin an infinite-half-life INHIBITS guardrail into the hypergraph."""
        engine = JitJatEngine(self.db_path)
        try:
            digest = hashlib.sha256(symbol.encode("utf-8")).hexdigest()[:10]
            node_id = f"INHIBITS-{digest}"
            return engine.upsert_node(
                node_id=node_id,
                canonical_symbol=symbol,
                spec_text=rule_text,
                node_type="INHIBITS",
                source_path="jitjat/bridges.py",
                entity_key=entity_key,
                track="VERBATIM",
                decay_half_life_days=None,
                updated_at=int(time.time()),
            )
        finally:
            engine.close()


class LangGraphJitJatRetriever:
    """Callable retriever wrapper compatible with LangGraph node/state graphs."""

    def __init__(
        self,
        db_path: str = "jitjat_cortex.db",
        use_qubo: bool = False,
        max_hops: int = 3,
        max_tokens: int = MICHELANGELO_MAX_TOKENS,
    ) -> None:
        self.db_path = db_path
        self.use_qubo = use_qubo
        self.max_hops = int(max_hops)
        self.max_tokens = min(int(max_tokens), MICHELANGELO_MAX_TOKENS)

    def retrieve(self, query: str) -> Dict[str, Any]:
        """Fetch a bounded <=350-token capsule dict for graph state injection."""
        engine = JitJatEngine(self.db_path)
        try:
            return engine.query_capsule(
                query_terms=query,
                max_hops=self.max_hops,
                max_tokens=self.max_tokens,
                use_qubo=self.use_qubo,
                record_access=True,
            )
        finally:
            engine.close()

    def invoke(self, query: str) -> List[Dict[str, Any]]:
        """LangChain/LangGraph-style document list output."""
        res = self.retrieve(query)
        return [
            {
                "page_content": res["capsule_text"],
                "metadata": {
                    "query": res["query"],
                    "estimated_tokens": res["estimated_tokens"],
                    "latency_ms": res["latency_ms"],
                    "packer": res["packer"],
                    "node_count": res["node_count"],
                },
            }
        ]

    def __call__(self, state_or_query: Any) -> Dict[str, Any]:
        """Callable node interface accepting a string query or LangGraph state dict."""
        if isinstance(state_or_query, str):
            return self.retrieve(state_or_query)
        if isinstance(state_or_query, dict):
            q = str(state_or_query.get("query") or state_or_query.get("input") or "")
            cap = self.retrieve(q)
            return {
                **state_or_query,
                "jitjat_capsule": cap["capsule_text"],
                "jitjat_meta": {
                    "estimated_tokens": cap["estimated_tokens"],
                    "latency_ms": cap["latency_ms"],
                    "packer": cap["packer"],
                    "node_count": cap["node_count"],
                },
            }
        raise TypeError("Expected str query or dict state for LangGraphJitJatRetriever.")


class CrewAIJitJatMiddleware:
    """Pre-turn context packer and post-execution feedback middleware for CrewAI."""

    def __init__(
        self,
        db_path: str = "jitjat_cortex.db",
        use_qubo: bool = False,
        max_tokens: int = MICHELANGELO_MAX_TOKENS,
    ) -> None:
        self.db_path = db_path
        self.use_qubo = use_qubo
        self.max_tokens = min(int(max_tokens), MICHELANGELO_MAX_TOKENS)

    def pack_context(self, task_description: str, max_hops: int = 3) -> Dict[str, Any]:
        """Pack a <=350-token context capsule for a CrewAI task."""
        engine = JitJatEngine(self.db_path)
        try:
            return engine.query_capsule(
                query_terms=task_description,
                max_hops=max_hops,
                max_tokens=self.max_tokens,
                use_qubo=self.use_qubo,
                record_access=True,
            )
        finally:
            engine.close()

    def record_task_outcome(
        self,
        pathway_key: str,
        outcome_class: str = "VERIFIED_PASS",
        reason: str = "",
    ) -> Dict[str, Any]:
        """Record CrewAI task outcome via the 4 Bounded Plasticity Laws."""
        return record_outcome(
            db_path=self.db_path,
            pathway_key=pathway_key,
            outcome_class=outcome_class,
            reason=reason,
        )

    def wrap_task(
        self,
        pathway_key: str,
        task_description: str,
        fn: Callable[[str], Any],
    ) -> Dict[str, Any]:
        """Execute ``fn(capsule_text)`` with automatic outcome plasticity recording."""
        cap = self.pack_context(task_description)
        try:
            output = fn(cap["capsule_text"])
            feedback = self.record_task_outcome(pathway_key, "VERIFIED_PASS")
            return {"output": output, "capsule": cap, "feedback": feedback}
        except Exception as exc:
            feedback = self.record_task_outcome(
                pathway_key,
                "ERR_LOGIC_ASSERT",
                reason=str(exc)[:240],
            )
            return {"output": None, "error": str(exc), "capsule": cap, "feedback": feedback}
