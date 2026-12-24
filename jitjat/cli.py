"""JITJAT Command-Line Interface & Stdlib JSON-RPC MCP Server."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import __version__
from .bootstrap import init_substrate_schema
from .engine import MICHELANGELO_MAX_TOKENS, JitJatEngine
from .plasticity import record_outcome
from .transducer import SkillTransducer

DEFAULT_DB = os.environ.get("JITJAT_DB", "jitjat_cortex.db")

MCP_TOOLS: List[Dict[str, Any]] = [
    {
        "name": "jitjat_query",
        "description": "Retrieve a <=350-token Michelangelo capsule via FTS5 + recursive CTE hypergraph traversal.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Search terms or task intent"},
                "max_hops": {"type": "integer", "default": 3},
                "max_tokens": {"type": "integer", "default": MICHELANGELO_MAX_TOKENS},
            },
            "required": ["query"],
        },
    },
    {
        "name": "jitjat_ingest",
        "description": "Compile a .SKILL.md, .md, or MCP JSON file/directory into zero-token-at-rest hypergraph tuples.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "File or directory path to ingest"},
            },
            "required": ["path"],
        },
    },
    {
        "name": "jitjat_feedback",
        "description": "Record execution outcome (VERIFIED_PASS, ERR_ENV_TRANSIENT, ERR_LOGIC_ASSERT) for bounded plasticity.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "pathway_key": {"type": "string"},
                "outcome_class": {
                    "type": "string",
                    "enum": ["VERIFIED_PASS", "ERR_ENV_TRANSIENT", "ERR_LOGIC_ASSERT"],
                },
                "reason": {"type": "string", "default": ""},
            },
            "required": ["pathway_key", "outcome_class"],
        },
    },
    {
        "name": "jitjat_stats",
        "description": "Return active node, hyperedge, incidence, and INHIBITS guardrail counts.",
        "inputSchema": {"type": "object", "properties": {}},
    },
]


def _handle_mcp_tool(
    db_path: str,
    name: str,
    args: Dict[str, Any],
    engine: Optional[JitJatEngine] = None,
) -> Dict[str, Any]:
    owns_engine = engine is None
    if name == "jitjat_query":
        eng = JitJatEngine(db_path) if owns_engine else engine
        assert eng is not None
        try:
            return eng.query_capsule(
                query_terms=str(args.get("query", "")),
                max_hops=int(args.get("max_hops", 3)),
                max_tokens=int(args.get("max_tokens", MICHELANGELO_MAX_TOKENS)),
            )
        finally:
            if owns_engine:
                eng.close()

    if name == "jitjat_ingest":
        eng = JitJatEngine(db_path) if owns_engine else engine
        assert eng is not None
        try:
            return SkillTransducer(eng).ingest_path(str(args["path"]))
        finally:
            if owns_engine:
                eng.close()

    if name == "jitjat_feedback":
        return record_outcome(
            db_path=db_path,
            pathway_key=str(args["pathway_key"]),
            outcome_class=str(args["outcome_class"]),
            reason=str(args.get("reason", "")),
        )

    if name == "jitjat_stats":
        eng = JitJatEngine(db_path) if owns_engine else engine
        assert eng is not None
        try:
            return eng.get_stats()
        finally:
            if owns_engine:
                eng.close()

    raise ValueError(f"Unknown tool: {name}")


def handle_mcp_message(
    msg: Dict[str, Any],
    db_path: str,
    engine: Optional[JitJatEngine] = None,
) -> Optional[Dict[str, Any]]:
    """Process a single JSON-RPC 2.0 MCP message and return a response dict (or None for notifications)."""
    if not isinstance(msg, dict):
        return {
            "jsonrpc": "2.0",
            "id": None,
            "error": {"code": -32600, "message": "Invalid Request: expected JSON object"},
        }

    method = msg.get("method")
    has_id = "id" in msg and msg.get("id") is not None
    req_id = msg.get("id")
    params = msg.get("params") or {}

    if not isinstance(method, str) or not method:
        return {
            "jsonrpc": "2.0",
            "id": req_id if has_id else None,
            "error": {"code": -32600, "message": "Invalid Request: missing method"},
        }

    if method.startswith("notifications/"):
        return None

    if not has_id:
        return {
            "jsonrpc": "2.0",
            "id": None,
            "error": {"code": -32600, "message": "Invalid Request: missing id"},
        }

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "jitjat-core", "version": __version__},
            },
        }

    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}

    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": MCP_TOOLS}}

    if method == "tools/call":
        tool_name = params.get("name", "")
        tool_args = params.get("arguments") or {}
        try:
            res = _handle_mcp_tool(db_path, tool_name, tool_args, engine=engine)
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(res)}],
                    "isError": False,
                },
            }
        except Exception as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": str(exc)}],
                    "isError": True,
                },
            }

    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def run_mcp_server(db_path: str) -> int:
    """Run the stdio JSON-RPC 2.0 MCP server loop with a persistent JitJatEngine."""
    engine = JitJatEngine(db_path)
    try:
        for raw_line in sys.stdin:
            line = raw_line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError as exc:
                err = {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": f"Parse error: {exc}"},
                }
                sys.stdout.write(json.dumps(err) + "\n")
                sys.stdout.flush()
                continue

            resp = handle_mcp_message(msg, db_path, engine=engine)
            if resp is not None:
                sys.stdout.write(json.dumps(resp) + "\n")
                sys.stdout.flush()
    finally:
        engine.close()
    return 0


def mcp_main(argv: Optional[List[str]] = None) -> int:
    """Console entry point for ``jitjat-mcp``."""
    parser = argparse.ArgumentParser(
        prog="jitjat-mcp",
        description="JITJAT Core stdio JSON-RPC 2.0 MCP server",
    )
    parser.add_argument("--db", default=DEFAULT_DB, help="SQLite DB path")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    args = parser.parse_args(argv)
    return run_mcp_server(args.db)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="jitjat",
        description="JITJAT Core: Sub-2.5ms SQLite WAL Hypergraph & 350-Token Capsule Engine",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init", help="Initialize a local SQLite WAL hypergraph DB")
    p_init.add_argument("--db", default=DEFAULT_DB, help="SQLite DB path")

    p_ingest = sub.add_parser("ingest", help="Compile .SKILL.md/.md/MCP JSON into hypergraph tuples")
    p_ingest.add_argument("path", help="File or directory path to ingest")
    p_ingest.add_argument("--db", default=DEFAULT_DB, help="SQLite DB path")

    p_query = sub.add_parser("query", help="Query FTS5 + recursive CTE for a <=350-token capsule")
    p_query.add_argument("text", help="Query terms")
    p_query.add_argument("--db", default=DEFAULT_DB, help="SQLite DB path")
    p_query.add_argument("--max-hops", type=int, default=3)
    p_query.add_argument("--max-tokens", type=int, default=MICHELANGELO_MAX_TOKENS)
    p_query.add_argument("--qubo", action="store_true", help="Enable optional NumPy QUBO/PLdSB packer")
    p_query.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output")

    p_trace = sub.add_parser("trace", help="Trace latency, BM25 scores, FadeMem decay, and excluded nodes")
    p_trace.add_argument("text", help="Query terms")
    p_trace.add_argument("--db", default=DEFAULT_DB, help="SQLite DB path")
    p_trace.add_argument("--max-hops", type=int, default=3)
    p_trace.add_argument("--max-tokens", type=int, default=MICHELANGELO_MAX_TOKENS)
    p_trace.add_argument("--qubo", action="store_true", help="Enable optional NumPy QUBO/PLdSB packer")
    p_trace.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output")

    p_diff = sub.add_parser("diff", help="Diff two JSONL hypergraph snapshots or export one")
    p_diff.add_argument("snapshot_a", nargs="?", help="First JSONL snapshot path")
    p_diff.add_argument("snapshot_b", nargs="?", help="Second JSONL snapshot path")
    p_diff.add_argument("--export", default=None, help="Export current DB nodes to a JSONL snapshot")
    p_diff.add_argument("--db", default=DEFAULT_DB, help="SQLite DB path (used with --export)")
    p_diff.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output")

    p_bench = sub.add_parser("bench", help="Run the reproducible Michelangelo Benchmark")
    p_bench.add_argument("--iterations", type=int, default=1000)
    p_bench.add_argument("--receipts", default=None, help="Optional JSON receipts output path")

    p_mcp = sub.add_parser("mcp", help="Launch stdlib JSON-RPC/stdio MCP server")
    p_mcp.add_argument("--db", default=DEFAULT_DB, help="SQLite DB path")

    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "init":
        init_substrate_schema(args.db)
        print(json.dumps({"status": "ok", "db": str(Path(args.db).resolve())}))
        return 0

    if args.command == "ingest":
        engine = JitJatEngine(args.db)
        try:
            res = SkillTransducer(engine).ingest_path(args.path)
            print(json.dumps(res, indent=2))
            return 0
        finally:
            engine.close()

    if args.command == "query":
        engine = JitJatEngine(args.db)
        try:
            res = engine.query_capsule(
                query_terms=args.text,
                max_hops=args.max_hops,
                max_tokens=args.max_tokens,
                use_qubo=args.qubo,
            )
            if args.as_json:
                print(json.dumps(res, indent=2))
            else:
                print(
                    f"[{res['latency_ms']:.3f} ms | {res['estimated_tokens']} tokens | "
                    f"{res['node_count']} nodes | packer={res['packer']}]"
                )
                print(res["capsule_text"])
            return 0
        finally:
            engine.close()

    if args.command == "trace":
        engine = JitJatEngine(args.db)
        try:
            res = engine.trace_query(
                query_terms=args.text,
                max_hops=args.max_hops,
                max_tokens=args.max_tokens,
                use_qubo=args.qubo,
            )
            if args.as_json:
                print(json.dumps(res, indent=2))
            else:
                print(
                    f"TRACE query='{res['query']}' latency={res['latency_ms']:.4f}ms "
                    f"packer={res['packer']} tokens={res['estimated_tokens']} "
                    f"selected={res['node_count']} excluded_temporal={len(res['excluded_temporal'])}"
                )
                for c in res["candidates"]:
                    bm25 = f"{c['bm25_score']:.4f}" if c["bm25_score"] is not None else "n/a"
                    print(
                        f"  + {c['node_id']} ({c['node_type']}/{c['track']}, pol={c['polarity']}) "
                        f"bm25={bm25} fade={c['fademem_weight']:.4f} eff={c['effective_score']:.4f} hop={c['depth']}"
                    )
                for ex in res["excluded_temporal"]:
                    print(
                        f"  - EXCLUDED {ex['node_id']} ({ex['canonical_symbol']}) "
                        f"superseded_by={ex['superseded_by']} valid_until={ex['valid_until']}"
                    )
            return 0
        finally:
            engine.close()

    if args.command == "diff":
        if args.export:
            engine = JitJatEngine(args.db)
            try:
                count = engine.export_snapshot(args.export)
                print(json.dumps({"status": "ok", "snapshot": str(Path(args.export).resolve()), "nodes": count}))
                return 0
            finally:
                engine.close()
        if not args.snapshot_a or not args.snapshot_b:
            parser.error("diff requires snapshot_a and snapshot_b, or --export <path>.")
        diff = JitJatEngine.diff_snapshots(args.snapshot_a, args.snapshot_b)
        if args.as_json:
            print(json.dumps(diff, indent=2))
        else:
            print(
                f"DIFF {diff['snapshot_a']} -> {diff['snapshot_b']}: "
                f"+{len(diff['added'])} added, -{len(diff['removed'])} removed, "
                f"~{len(diff['modified'])} modified, ^{len(diff['superseded'])} superseded"
            )
            for nid in diff["added"]:
                print(f"  + {nid}")
            for nid in diff["removed"]:
                print(f"  - {nid}")
            for s in diff["superseded"]:
                print(f"  ^ {s['node_id']} -> {s['new_superseded_by']}")
            for m in diff["modified"]:
                print(f"  ~ {m['node_id']} ({m['status_before']} -> {m['status_after']})")
        return 0

    if args.command == "bench":
        from .benchmark import run_michelangelo_benchmark

        receipts_path = args.receipts or str(Path.cwd() / "BENCHMARK_RECEIPTS.json")
        run_michelangelo_benchmark(iterations=args.iterations, receipts_path=receipts_path)
        return 0

    if args.command == "mcp":
        return run_mcp_server(args.db)

    return 1


if __name__ == "__main__":
    sys.exit(main())
