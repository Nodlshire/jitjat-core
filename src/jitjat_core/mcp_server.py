#!/usr/bin/env python3
"""
jitjat-mcp v8.0 — Model Context Protocol (MCP) JSON-RPC 2.0 stdio server.
Supports `--allowed-scopes` write-scope restriction (OverReach mitigation) so an agent
cannot read or mutate memories outside its authorized scope.
"""
import argparse
import json
import os
import sys
from pathlib import Path

from .engine import JITJATEngine
from . import __version__

PROTOCOL_VERSION = "2024-11-05"

TOOLS = [
    {
        "name": "jitjat_remember",
        "description": "Typed ADD/UPDATE memory write with calendar anchoring, bi-temporal superseding, source lineage, and cascade invalidation.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {"type": "string"},
                "scope": {"type": "string", "default": "default"},
                "session_id": {"type": "string", "default": "default"},
                "event_date": {"type": "string", "default": ""},
                "speaker": {"type": "string", "default": ""},
                "entity_key": {"type": "string", "default": ""},
                "source_id": {"type": "string", "default": ""},
                "derived_from_sources": {"type": "array", "items": {"type": "string"}},
                "depends_on": {"type": "array", "items": {"type": "string"}},
                "tags": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["text"],
        },
    },
    {
        "name": "jitjat_recall",
        "description": "Hybrid local recall (FTS5 + dense vectors + entity graph + diversity-aware token packing) scoped strictly to `scope`.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "scope": {"type": "string", "default": "default"},
                "budget_tokens": {"type": "integer", "default": 850},
                "max_per_session": {"type": "integer", "default": 2},
                "max_items": {"type": "integer", "default": 10},
                "hydrate_sources": {"type": "boolean", "default": False},
            },
            "required": ["query"],
        },
    },
    {
        "name": "jitjat_pin_invariant",
        "description": "Pin an uncompressed, non-decaying governing rule (`polarity = -1`) strictly at position #1 within `scope`.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "rule_text": {"type": "string"},
                "scope": {"type": "string", "default": "default"},
                "entity_key": {"type": "string", "default": ""},
                "tags": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["rule_text"],
        },
    },
    {
        "name": "jitjat_forget",
        "description": "Explicitly delete an `entity_key` within `scope` and cascade invalidation to dependent records.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "entity_key": {"type": "string"},
                "scope": {"type": "string", "default": "default"},
                "cascade": {"type": "boolean", "default": True},
            },
            "required": ["entity_key"],
        },
    },
    {
        "name": "jitjat_withdraw_source",
        "description": "Withdraw a raw source document and purge all derived memories linked to it via provenance.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "source_id": {"type": "string"},
                "scope": {"type": "string", "default": "default"},
                "cascade": {"type": "boolean", "default": True},
            },
            "required": ["source_id"],
        },
    },
    {
        "name": "jitjat_trace",
        "description": "Inspect exact retrieval channel scores, excluded records, and latency for debugging.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "scope": {"type": "string", "default": "default"},
                "budget_tokens": {"type": "integer", "default": 850},
            },
            "required": ["query"],
        },
    },
    {
        "name": "jitjat_stats",
        "description": "Return active/inactive memory counts, scope breakdown, and active vector backend.",
        "inputSchema": {"type": "object", "properties": {}},
    },
]


def handle_rpc(engine: JITJATEngine, req: dict, allowed_scopes: set[str] | None = None) -> dict | None:
    method = req.get("method", "")
    req_id = req.get("id")
    params = req.get("params") or {}

    if method == "notifications/initialized":
        return None
    if method == "initialize":
        return {
            "jsonrpc": "2.0", "id": req_id,
            "result": {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "jitjat-mcp", "version": __version__},
            },
        }
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}}
    if method == "tools/call":
        tname = params.get("name", "")
        args = params.get("arguments") or {}
        req_scope = str(args.get("scope", "default")).strip().lower() or "default"
        if allowed_scopes is not None and tname != "jitjat_stats" and req_scope not in allowed_scopes:
            return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32003, "message": f"Scope '{req_scope}' denied by server write-scope policy."}}
        try:
            if tname == "jitjat_remember":
                out = engine.remember(
                    text=str(args["text"]), scope=req_scope,
                    session_id=str(args.get("session_id", "default")),
                    event_date=str(args.get("event_date", "")),
                    speaker=str(args.get("speaker", "")),
                    entity_key=str(args.get("entity_key", "")),
                    source_id=str(args.get("source_id", "")),
                    derived_from_sources=args.get("derived_from_sources"),
                    depends_on=args.get("depends_on"),
                    tags=args.get("tags"),
                )
            elif tname == "jitjat_recall":
                out = engine.recall(
                    query=str(args["query"]), scope=req_scope,
                    budget_tokens=int(args.get("budget_tokens", 850)),
                    max_per_session=int(args.get("max_per_session", 2)),
                    max_items=int(args.get("max_items", 10)),
                    hydrate_sources=bool(args.get("hydrate_sources", False)),
                )
            elif tname == "jitjat_pin_invariant":
                out = engine.pin_invariant(
                    rule_text=str(args["rule_text"]), scope=req_scope,
                    entity_key=str(args.get("entity_key", "")), tags=args.get("tags"),
                )
            elif tname == "jitjat_forget":
                out = engine.forget(entity_key=str(args["entity_key"]), scope=req_scope, cascade=bool(args.get("cascade", True)))
            elif tname == "jitjat_withdraw_source":
                out = engine.withdraw_source(source_id=str(args["source_id"]), scope=req_scope, cascade=bool(args.get("cascade", True)))
            elif tname == "jitjat_trace":
                out = engine.trace_recall(query=str(args["query"]), scope=req_scope, budget_tokens=int(args.get("budget_tokens", 850)))
            elif tname == "jitjat_stats":
                out = engine.stats()
            else:
                return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Unknown tool: {tname}"}}
            return {"jsonrpc": "2.0", "id": req_id, "result": {"content": [{"type": "text", "text": json.dumps(out, ensure_ascii=False)}]}}
        except Exception as exc:
            return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32000, "message": str(exc)}}
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Unsupported method: {method}"}}


def main():
    ap = argparse.ArgumentParser(description="jitjat-mcp v8.0 stdio MCP server")
    ap.add_argument("--db", default=os.environ.get("JITJAT_DB_PATH", str(Path.home() / ".jitjat" / "memory.db")))
    ap.add_argument("--allowed-scopes", default="", help="Comma-separated list of authorized scopes (empty = allow all)")
    ap.add_argument("--no-download", action="store_true", help="Disable downloading local model2vec weights")
    args = ap.parse_args()
    if args.db != ":memory:":
        Path(args.db).parent.mkdir(parents=True, exist_ok=True)
    allowed = {s.strip().lower() for s in args.allowed_scopes.split(",") if s.strip()} or None
    engine = JITJATEngine(args.db, allow_model_download=(not args.no_download))
    for raw_line in sys.stdin:
        raw_line = raw_line.strip()
        if not raw_line:
            continue
        try:
            req = json.loads(raw_line)
            resp = handle_rpc(engine, req, allowed_scopes=allowed)
            if resp is not None:
                sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
                sys.stdout.flush()
        except Exception as exc:
            sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": str(exc)}}) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
