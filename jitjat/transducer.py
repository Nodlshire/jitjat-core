"""Inbound .SKILL.md & MCP Tool Schema Transducer.

Deterministically compiles flat Markdown skill files (.SKILL.md / .md)
and MCP JSON tool schemas into zero-token-at-rest N-ary hypergraph nodes,
edges, and FTS5 lexicon entries while preserving existing Hebbian weights.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any, Dict, List, Tuple

from .engine import JitJatEngine


class TransducerError(ValueError):
    """Raised when an input skill or MCP schema cannot be parsed."""


def _stable_id(prefix: str, key: str) -> str:
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:12].upper()
    return f"{prefix}-{digest}"


def _parse_frontmatter(text: str) -> Tuple[Dict[str, str], str]:
    """Extract simple YAML-style key: value frontmatter from Markdown."""
    if not text.startswith("---"):
        return {}, text
    parts = text.split("---", 2)
    if len(parts) < 3:
        return {}, text
    meta: Dict[str, str] = {}
    for line in parts[1].splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            meta[k.strip().lower()] = v.strip().strip('"').strip("'")
    return meta, parts[2].strip()


def _extract_markdown_sections(body: str) -> List[Tuple[str, str]]:
    """Split Markdown body into (heading, content) pairs."""
    sections: List[Tuple[str, str]] = []
    current_heading = "Overview"
    buf: List[str] = []
    for line in body.splitlines():
        m = re.match(r"^(#{1,4})\s+(.+)$", line)
        if m:
            content = "\n".join(buf).strip()
            if content:
                sections.append((current_heading, content))
            current_heading = m.group(2).strip()
            buf = []
        else:
            buf.append(line)
    tail = "\n".join(buf).strip()
    if tail:
        sections.append((current_heading, tail))
    return sections


class SkillTransducer:
    """Compiles Markdown skills and MCP JSON schemas into the JITJAT hypergraph."""

    def __init__(self, engine: JitJatEngine) -> None:
        self.engine = engine

    def ingest_markdown(self, file_path: Path) -> Dict[str, Any]:
        """Compile a .SKILL.md or .md file into hypergraph nodes and edges."""
        text = file_path.read_text(encoding="utf-8")
        if not text.strip():
            raise TransducerError(f"Empty markdown file: {file_path}")

        meta, body = _parse_frontmatter(text)
        skill_name = meta.get("name") or file_path.stem.replace(".SKILL", "")
        description = meta.get("description") or (body.splitlines()[0][:200] if body else skill_name)
        root_symbol = f"SKILL:{skill_name}"
        root_id = _stable_id("FAC", root_symbol)

        with self.engine.transaction():
            self.engine.upsert_node(
                node_id=root_id,
                canonical_symbol=root_symbol,
                spec_text=description,
                node_type="FACULTY",
                source_path=str(file_path),
                ast_locator="frontmatter",
                spec_summary=description[:240],
                surface_aliases=f"{skill_name} {file_path.stem} {description[:120]}",
                commit=False,
            )

            sections = _extract_markdown_sections(body)
            created_nodes = [root_id]
            created_edges: List[str] = []

            for idx, (heading, content) in enumerate(sections):
                upper_h = heading.upper()
                if "INVARIANT" in upper_h or "FORBIDDEN" in upper_h or "NEVER" in upper_h or "RULE" in upper_h:
                    node_type = "INVARIANT"
                    rel_type = "ENFORCES"
                elif "TEST" in upper_h or "VERIFY" in upper_h:
                    node_type = "TEST_GATE"
                    rel_type = "REQUIRES"
                else:
                    node_type = "SPEC"
                    rel_type = "COMPILES_TO"

                sec_symbol = f"{root_symbol}#{heading}"
                sec_id = _stable_id(node_type[:3], sec_symbol)
                compact_text = re.sub(r"\s+", " ", content).strip()[:600]
                self.engine.upsert_node(
                    node_id=sec_id,
                    canonical_symbol=sec_symbol,
                    spec_text=compact_text,
                    node_type=node_type,
                    source_path=str(file_path),
                    ast_locator=f"section:{idx}:{heading}",
                    spec_summary=f"{heading}: {compact_text[:180]}",
                    surface_aliases=f"{skill_name} {heading}",
                    commit=False,
                )
                edge_id = _stable_id("EDGE", f"{root_id}->{sec_id}:{rel_type}")
                self.engine.add_hyperedge(
                    source_ids=[root_id],
                    target_ids=[sec_id],
                    relation_type=rel_type,
                    edge_id=edge_id,
                    weight_w=0.65,
                    preserve_weight_on_conflict=True,
                    commit=False,
                )
                created_nodes.append(sec_id)
                created_edges.append(edge_id)

        return {
            "source": str(file_path),
            "root_node_id": root_id,
            "nodes_ingested": len(created_nodes),
            "edges_ingested": len(created_edges),
            "raw_bytes": len(text.encode("utf-8")),
        }

    def ingest_mcp_json(self, file_path: Path) -> Dict[str, Any]:
        """Compile an MCP tool definition JSON (single tool or tools list) into hypergraph tuples."""
        raw = file_path.read_text(encoding="utf-8")
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise TransducerError(f"Invalid MCP JSON in {file_path}: {exc}") from exc

        if isinstance(data, dict) and "tools" in data and isinstance(data["tools"], list):
            tools = data["tools"]
        elif isinstance(data, list):
            tools = data
        elif isinstance(data, dict) and "name" in data:
            tools = [data]
        else:
            raise TransducerError(f"Unrecognized MCP schema structure in {file_path}")

        nodes_count = 0
        edges_count = 0
        with self.engine.transaction():
            for tool in tools:
                name = str(tool.get("name") or "").strip()
                if not name:
                    continue
                desc = str(tool.get("description") or name).strip()
                schema = tool.get("inputSchema") or tool.get("parameters") or {}
                props = list((schema.get("properties") or {}).keys())
                required = list(schema.get("required") or [])
                sig = f"{name}({', '.join(props)})" if props else f"{name}()"
                spec_text = f"{sig} - {desc[:300]}"
                if required:
                    spec_text += f" [required: {', '.join(required)}]"

                tool_symbol = f"TOOL:{name}"
                tool_id = _stable_id("TOOL", tool_symbol)
                self.engine.upsert_node(
                    node_id=tool_id,
                    canonical_symbol=tool_symbol,
                    spec_text=spec_text,
                    node_type="TOOL",
                    source_path=str(file_path),
                    ast_locator=f"tool:{name}",
                    spec_summary=spec_text[:240],
                    surface_aliases=f"{name} {' '.join(props)} {desc[:120]}",
                    commit=False,
                )
                nodes_count += 1

                if required:
                    inv_symbol = f"INV:{name}:required"
                    inv_id = _stable_id("INV", inv_symbol)
                    self.engine.upsert_node(
                        node_id=inv_id,
                        canonical_symbol=inv_symbol,
                        spec_text=f"Required parameters for {name}: {', '.join(required)}",
                        node_type="INVARIANT",
                        source_path=str(file_path),
                        ast_locator=f"tool:{name}:required",
                        surface_aliases=f"{name} {' '.join(required)}",
                        commit=False,
                    )
                    edge_id = _stable_id("EDGE", f"{tool_id}->{inv_id}:REQUIRES")
                    self.engine.add_hyperedge(
                        source_ids=[tool_id],
                        target_ids=[inv_id],
                        relation_type="REQUIRES",
                        edge_id=edge_id,
                        weight_w=0.75,
                        preserve_weight_on_conflict=True,
                        commit=False,
                    )
                    nodes_count += 1
                    edges_count += 1

        return {
            "source": str(file_path),
            "nodes_ingested": nodes_count,
            "edges_ingested": edges_count,
            "raw_bytes": len(raw.encode("utf-8")),
        }

    def ingest_path(self, target: str | Path) -> Dict[str, Any]:
        """Ingest a file or directory of .md/.SKILL.md/.json files."""
        path = Path(target)
        if not path.exists():
            raise TransducerError(f"Path not found: {path}")

        files = [path] if path.is_file() else sorted(
            p for p in path.rglob("*")
            if p.is_file() and p.suffix.lower() in {".md", ".json"}
        )
        total_nodes = 0
        total_edges = 0
        total_bytes = 0
        processed: List[str] = []

        with self.engine.transaction():
            for f in files:
                if f.suffix.lower() == ".md":
                    res = self.ingest_markdown(f)
                else:
                    res = self.ingest_mcp_json(f)
                total_nodes += res["nodes_ingested"]
                total_edges += res["edges_ingested"]
                total_bytes += res["raw_bytes"]
                processed.append(str(f))

        return {
            "files_processed": len(processed),
            "nodes_ingested": total_nodes,
            "edges_ingested": total_edges,
            "raw_bytes": total_bytes,
            "estimated_raw_tokens": (total_bytes + 3) // 4,
        }
