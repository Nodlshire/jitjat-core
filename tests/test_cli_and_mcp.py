"""Tests for the CLI commands and stdlib JSON-RPC MCP stdio server."""

import json
import subprocess
import sys
from pathlib import Path


def test_cli_init_ingest_query(tmp_path: Path) -> None:
    db_file = tmp_path / "cli.db"
    skill_file = tmp_path / "canary.SKILL.md"
    skill_file.write_text(
        "---\nname: canary_gate\ndescription: Verify canary metrics before rollout.\n---\n"
        "# Checks\nCheck error rate < 0.1%.\n",
        encoding="utf-8",
    )

    r_init = subprocess.run(
        [sys.executable, "-m", "jitjat.cli", "init", "--db", str(db_file)],
        capture_output=True,
        text=True,
        check=True,
    )
    assert json.loads(r_init.stdout)["status"] == "ok"

    r_ing = subprocess.run(
        [sys.executable, "-m", "jitjat.cli", "ingest", str(skill_file), "--db", str(db_file)],
        capture_output=True,
        text=True,
        check=True,
    )
    assert json.loads(r_ing.stdout)["nodes_ingested"] >= 1

    r_q = subprocess.run(
        [sys.executable, "-m", "jitjat.cli", "query", "canary rollout", "--db", str(db_file), "--json"],
        capture_output=True,
        text=True,
        check=True,
    )
    q_data = json.loads(r_q.stdout)
    assert q_data["node_count"] >= 1
    assert q_data["estimated_tokens"] <= 350


def test_mcp_stdio_jsonrpc_roundtrip(tmp_path: Path) -> None:
    db_file = tmp_path / "mcp.db"
    skill_file = tmp_path / "backup.SKILL.md"
    skill_file.write_text(
        "---\nname: db_backup\ndescription: Snapshot database before schema migration.\n---\n",
        encoding="utf-8",
    )

    requests = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "jitjat_ingest", "arguments": {"path": str(skill_file)}},
        },
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {"name": "jitjat_query", "arguments": {"query": "snapshot migration"}},
        },
        {
            "jsonrpc": "2.0",
            "id": 5,
            "method": "tools/call",
            "params": {
                "name": "jitjat_feedback",
                "arguments": {"pathway_key": "db_backup", "outcome_class": "VERIFIED_PASS"},
            },
        },
        {
            "jsonrpc": "2.0",
            "id": 6,
            "method": "tools/call",
            "params": {"name": "jitjat_stats", "arguments": {}},
        },
    ]
    stdin_payload = "\n".join(json.dumps(r) for r in requests) + "\n"

    proc = subprocess.run(
        [sys.executable, "-m", "jitjat.cli", "mcp", "--db", str(db_file)],
        input=stdin_payload,
        capture_output=True,
        text=True,
        check=True,
    )
    responses = [json.loads(line) for line in proc.stdout.strip().splitlines() if line.strip()]
    assert [r["id"] for r in responses] == [1, 2, 3, 4, 5, 6]
    assert responses[0]["result"]["serverInfo"]["name"] == "jitjat-core"
    assert len(responses[1]["result"]["tools"]) == 4

    query_payload = json.loads(responses[3]["result"]["content"][0]["text"])
    assert query_payload["node_count"] >= 1
    stats_payload = json.loads(responses[5]["result"]["content"][0]["text"])
    assert stats_payload["nodes"] >= 1
