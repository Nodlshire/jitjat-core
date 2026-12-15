#!/usr/bin/env python3
"""Developer CLI for jitjat-core (`jitjat trace`, `jitjat stats`, `jitjat diff`)."""
import argparse
import json
import os
from pathlib import Path

from .engine import JITJATEngine


def main():
    ap = argparse.ArgumentParser(prog="jitjat", description="JITJAT v8.0 developer inspection CLI")
    ap.add_argument("--db", default=os.environ.get("JITJAT_DB_PATH", str(Path.home() / ".jitjat" / "memory.db")))
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_tr = sub.add_parser("trace", help="Trace exact retrieval channel scores, exclusions, and token selection")
    p_tr.add_argument("query")
    p_tr.add_argument("--scope", default="default")
    p_tr.add_argument("--budget", type=int, default=850)

    sub.add_parser("stats", help="Show active/superseded/deleted/withdrawn counts and backend status")

    p_df = sub.add_parser("diff", help="Show recent MemCtrl ADD/UPDATE/DELETE/WITHDRAW_SOURCE transactions")
    p_df.add_argument("--limit", type=int, default=20)

    args = ap.parse_args()
    eng = JITJATEngine(args.db, allow_model_download=False)
    if args.cmd == "trace":
        print(json.dumps(eng.trace_recall(args.query, scope=args.scope, budget_tokens=args.budget), indent=2))
    elif args.cmd == "stats":
        print(json.dumps(eng.stats(), indent=2))
    elif args.cmd == "diff":
        rows = eng.conn.execute(
            "SELECT tx_id, timestamp_utc, scope, op, entity_key, target_ids_json, reason FROM jitjat_tx_log ORDER BY tx_id DESC LIMIT ?",
            (args.limit,),
        ).fetchall()
        out = [{"tx_id": r[0], "ts": r[1], "scope": r[2], "op": r[3], "entity_key": r[4], "targets": json.loads(r[5]), "reason": r[6]} for r in rows]
        print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()
