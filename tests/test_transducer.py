"""Tests for the .SKILL.md and MCP JSON transducer."""

import json
import sqlite3
from pathlib import Path

from jitjat.engine import JitJatEngine
from jitjat.transducer import SkillTransducer


def test_ingest_skill_md_and_preserve_weights_on_recompile(tmp_path: Path) -> None:
    db_file = tmp_path / "transducer.db"
    skill_file = tmp_path / "sql_audit.SKILL.md"
    skill_file.write_text(
        "---\n"
        "name: sql_audit\n"
        "description: Audit SQL migrations safely.\n"
        "---\n\n"
        "# Procedure\n"
        "Run EXPLAIN before executing DDL.\n\n"
        "# Invariants\n"
        "Never drop tables without snapshot.\n",
        encoding="utf-8",
    )

    engine = JitJatEngine(str(db_file))
    try:
        transducer = SkillTransducer(engine)
        res1 = transducer.ingest_markdown(skill_file)
        assert res1["nodes_ingested"] == 3
        assert res1["edges_ingested"] == 2

        # Manually update an edge weight to simulate learned Hebbian LTP
        conn = sqlite3.connect(str(db_file))
        try:
            conn.execute("UPDATE synaptic_hypergraph_edges SET weight_w = 0.92;")
            conn.commit()
        finally:
            conn.close()

        # Re-compile the same skill; weight must be preserved
        transducer.ingest_markdown(skill_file)
        conn = sqlite3.connect(str(db_file))
        try:
            weights = [
                r[0]
                for r in conn.execute("SELECT weight_w FROM synaptic_hypergraph_edges;").fetchall()
            ]
        finally:
            conn.close()
        assert all(w == 0.92 for w in weights)

        capsule = engine.query_capsule("sql_audit snapshot")
        assert capsule["node_count"] >= 1
    finally:
        engine.close()


def test_ingest_mcp_json_schema(tmp_path: Path) -> None:
    db_file = tmp_path / "mcp_ingest.db"
    mcp_file = tmp_path / "tools.json"
    mcp_file.write_text(
        json.dumps(
            {
                "tools": [
                    {
                        "name": "deploy_service",
                        "description": "Deploy microservice to staging.",
                        "inputSchema": {
                            "type": "object",
                            "properties": {
                                "service": {"type": "string"},
                                "version": {"type": "string"},
                            },
                            "required": ["service", "version"],
                        },
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    engine = JitJatEngine(str(db_file))
    try:
        res = SkillTransducer(engine).ingest_mcp_json(mcp_file)
        assert res["nodes_ingested"] == 2
        assert res["edges_ingested"] == 1
        capsule = engine.query_capsule("deploy_service staging")
        assert "TOOL:deploy_service" in capsule["capsule_text"]
    finally:
        engine.close()
