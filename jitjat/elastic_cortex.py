"""JITJAT Michelangelo Capsule & Volatile /dev/shm Lifecycle.

Provides:
1. Strict <= 350-token (<= 1,400-char) capsule clamping.
2. Three-tier progressive hydration (Tier 1 index, Tier 2 slice, Tier 3 capsule).
3. Context-managed volatile /dev/shm capsule mounting with guaranteed post-execution unlink().
4. Two-way elastic JAT/JIT compaction and compound archetype recording.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import tempfile
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

from .bootstrap import configure_connection

MICHELANGELO_MAX_TOKENS = 350
MICHELANGELO_MAX_CHARS = 1400


class CapsuleBudgetError(ValueError):
    """Raised when a capsule or hydration request violates budget invariants."""


@dataclass
class FacultyManifest:
    """Descriptor for registering an elastic cognitive faculty."""

    faculty_id: str
    domain: str
    symbol_name: str
    category: str = "EXECUTION_KERNEL"
    initial_jat_ratio: int = 25
    affordance: str = ""
    wisdom_heuristics: List[str] = field(default_factory=list)
    negative_invariants: List[str] = field(default_factory=list)
    procedural_jit_payload: str = ""


def clamp_to_michelangelo(text: str, max_tokens: int = MICHELANGELO_MAX_TOKENS) -> str:
    """Clamp text strictly to <= max_tokens (4 chars/token heuristic, <= 1,400 chars)."""
    max_chars = min(MICHELANGELO_MAX_CHARS, max_tokens * 4)
    if len(text) <= max_chars:
        return text
    if max_chars <= 3:
        return text[:max_chars]
    return text[: max_chars - 3].rstrip() + "..."


def estimate_tokens(text: str) -> int:
    """Estimate token count using deterministic 4-chars-per-token upper bound."""
    if not text:
        return 0
    return (len(text) + 3) // 4


class ElasticJitJatCortex:
    """SQLite WAL cortex with 3-tier hydration, /dev/shm capsules, and two-way elasticity."""

    FLOORS = {"UTILITY": 5, "EXECUTION_KERNEL": 10, "INVARIANT_GUARD": 18}
    CEILINGS = {"UTILITY": 25, "EXECUTION_KERNEL": 35, "INVARIANT_GUARD": 40}

    def __init__(self, db_path: str = ":memory:", shm_dir: Optional[str] = None) -> None:
        self.db_path = db_path
        self.conn = sqlite3.connect(db_path, timeout=30.0)
        configure_connection(self.conn)
        base_shm = Path("/dev/shm") if Path("/dev/shm").exists() else Path(tempfile.gettempdir())
        self.shm_dir = Path(shm_dir) if shm_dir else (base_shm / "jitjat_capsules")
        self.shm_dir.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _init_schema(self) -> None:
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS cortical_faculties (
                faculty_id TEXT PRIMARY KEY,
                domain TEXT NOT NULL,
                symbol_name TEXT NOT NULL,
                category TEXT NOT NULL,
                jat_ratio_percent INTEGER NOT NULL,
                maturity_stage TEXT NOT NULL,
                execution_count INTEGER DEFAULT 0,
                failure_count INTEGER DEFAULT 0,
                hebbian_weight INTEGER DEFAULT 50000,
                wisdom_json TEXT NOT NULL,
                negative_invariants_json TEXT NOT NULL,
                procedural_payload TEXT NOT NULL DEFAULT '',
                affordance TEXT NOT NULL DEFAULT '',
                updated_at INTEGER NOT NULL DEFAULT 0
            );
            CREATE INDEX IF NOT EXISTS idx_cortex_domain_sym
                ON cortical_faculties(domain, symbol_name);
            CREATE INDEX IF NOT EXISTS idx_cortex_updated
                ON cortical_faculties(updated_at DESC);

            CREATE TABLE IF NOT EXISTS compound_archetypes (
                archetype_id TEXT PRIMARY KEY,
                task_signature TEXT NOT NULL UNIQUE,
                faculty_ids_json TEXT NOT NULL,
                adaptation_rules_json TEXT NOT NULL,
                execution_count INTEGER DEFAULT 1
            );
            """
        )
        self.conn.commit()

    def register_faculty(self, manifest: FacultyManifest) -> Dict[str, Any]:
        """Register a faculty in SQLite cold storage with zero /dev/shm residue at rest."""
        now = int(time.time())
        self.conn.execute(
            """
            INSERT OR REPLACE INTO cortical_faculties (
                faculty_id, domain, symbol_name, category, jat_ratio_percent,
                maturity_stage, wisdom_json, negative_invariants_json,
                procedural_payload, affordance, updated_at
            ) VALUES (?, ?, ?, ?, ?, 'NOVICE_CONSCIOUS', ?, ?, ?, ?, ?);
            """,
            (
                manifest.faculty_id,
                manifest.domain,
                manifest.symbol_name,
                manifest.category,
                manifest.initial_jat_ratio,
                json.dumps(manifest.wisdom_heuristics),
                json.dumps(manifest.negative_invariants),
                manifest.procedural_jit_payload,
                manifest.affordance,
                now,
            ),
        )
        self.conn.commit()
        return {"faculty_id": manifest.faculty_id, "jat_ratio": manifest.initial_jat_ratio}

    def _build_capsule_payload(
        self,
        faculty_id: str,
        max_tokens: int = MICHELANGELO_MAX_TOKENS,
    ) -> Dict[str, Any]:
        row = self.conn.execute(
            "SELECT * FROM cortical_faculties WHERE faculty_id = ?;",
            (faculty_id,),
        ).fetchone()
        if not row:
            raise KeyError(f"Faculty {faculty_id} not registered")

        wisdom = json.loads(row["wisdom_json"])
        invariants = json.loads(row["negative_invariants_json"])
        raw_body = "\n".join(
            [
                f"[{row['domain']}::{row['symbol_name']}] {row['affordance']}".strip(),
                *[f"INV: {inv}" for inv in invariants],
                *[f"WISDOM: {w}" for w in wisdom],
                row["procedural_payload"],
            ]
        ).strip()

        clamped_text = clamp_to_michelangelo(raw_body, max_tokens=max_tokens)
        return {
            "faculty_id": faculty_id,
            "estimated_tokens": estimate_tokens(clamped_text),
            "capsule_text": clamped_text,
        }

    @contextmanager
    def mount_capsule(
        self,
        faculty_id: str,
        max_tokens: int = MICHELANGELO_MAX_TOKENS,
    ) -> Iterator[Path]:
        """Mount a <= 350-token volatile capsule in /dev/shm (mode 0o600) and unlink it on exit."""
        payload = self._build_capsule_payload(faculty_id, max_tokens=max_tokens)
        capsule_path = self.shm_dir / f"{faculty_id}.{int(time.time_ns())}.jit.json"
        fd = os.open(str(capsule_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(json.dumps(payload))
        except Exception:
            capsule_path.unlink(missing_ok=True)
            raise
        try:
            yield capsule_path
        finally:
            try:
                capsule_path.unlink(missing_ok=True)
            except OSError:
                pass

    def tier1_index_search(self, domain: str, limit: int = 5) -> List[Dict[str, str]]:
        """Tier 1: Sub-millisecond pointer lookup returning only IDs and symbols."""
        rows = self.conn.execute(
            """
            SELECT faculty_id, domain, symbol_name, maturity_stage
            FROM cortical_faculties
            WHERE domain = ?
            ORDER BY updated_at DESC
            LIMIT ?;
            """,
            (domain, int(limit)),
        ).fetchall()
        return [dict(r) for r in rows]

    def tier2_timeline_slice(
        self,
        domain: str,
        since_ts: int = 0,
        limit: int = 5,
    ) -> List[Dict[str, Any]]:
        """Tier 2: Bounded timeline slice without loading full procedural payloads."""
        rows = self.conn.execute(
            """
            SELECT faculty_id, symbol_name, jat_ratio_percent, maturity_stage, updated_at
            FROM cortical_faculties
            WHERE domain = ? AND updated_at >= ?
            ORDER BY updated_at DESC
            LIMIT ?;
            """,
            (domain, int(since_ts), int(limit)),
        ).fetchall()
        return [dict(r) for r in rows]

    def tier3_hydrate_capsule(
        self,
        faculty_id: str,
        max_tokens: int = MICHELANGELO_MAX_TOKENS,
    ) -> Dict[str, Any]:
        """Tier 3: Surgical in-memory hydration clamped strictly to <= 350 tokens."""
        t0 = time.perf_counter()
        data = self._build_capsule_payload(faculty_id, max_tokens=max_tokens)
        data["latency_ms"] = round((time.perf_counter() - t0) * 1000.0, 4)
        return data

    def evolve_faculty(
        self,
        faculty_id: str,
        succeeded: bool = True,
        learned_wisdom: Optional[str] = None,
        new_invariant: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Apply two-way elastic compaction on success or re-expansion on failure."""
        row = self.conn.execute(
            "SELECT * FROM cortical_faculties WHERE faculty_id = ?;",
            (faculty_id,),
        ).fetchone()
        if not row:
            raise KeyError(f"Faculty {faculty_id} not registered")

        cat = row["category"]
        old_ratio = row["jat_ratio_percent"]
        exec_cnt = row["execution_count"] + (1 if succeeded else 0)
        fail_cnt = row["failure_count"] + (0 if succeeded else 1)

        floor = self.FLOORS.get(cat, 10)
        ceiling = self.CEILINGS.get(cat, 35)

        if not succeeded:
            new_ratio = min(ceiling, old_ratio + 5)
        else:
            reliability = exec_cnt / max(1, exec_cnt + fail_cnt * 3)
            drop = max(1, int((exec_cnt // 5) * reliability))
            new_ratio = max(floor, old_ratio - drop)

        if new_ratio <= 10:
            stage = "MUSCLE_MEMORY_MASTER"
        elif new_ratio <= 20:
            stage = "VETERAN_REFLEX"
        else:
            stage = "CONSOLIDATED"

        wisdom = json.loads(row["wisdom_json"])
        invariants = json.loads(row["negative_invariants_json"])

        if learned_wisdom and learned_wisdom not in wisdom:
            wisdom.append(learned_wisdom)
        if new_invariant and new_invariant not in invariants:
            invariants.append(new_invariant)

        weight_delta = 5000 if succeeded else -25000
        self.conn.execute(
            """
            UPDATE cortical_faculties
            SET jat_ratio_percent = ?, maturity_stage = ?, execution_count = ?,
                failure_count = ?, hebbian_weight = hebbian_weight + ?,
                wisdom_json = ?, negative_invariants_json = ?, updated_at = ?
            WHERE faculty_id = ?;
            """,
            (
                new_ratio,
                stage,
                exec_cnt,
                fail_cnt,
                weight_delta,
                json.dumps(wisdom),
                json.dumps(invariants),
                int(time.time()),
                faculty_id,
            ),
        )
        self.conn.commit()
        return {
            "faculty_id": faculty_id,
            "old_ratio": old_ratio,
            "new_ratio": new_ratio,
            "stage": stage,
            "wisdom_count": len(wisdom),
        }

    def record_archetype(
        self,
        task_signature: str,
        faculty_ids: List[str],
        adaptation_rules: Optional[List[str]] = None,
    ) -> str:
        """Record or increment a co-activated compound archetype signature."""
        arch_id = "ARCH-" + hashlib.sha256(task_signature.encode("utf-8")).hexdigest()[:8].upper()
        self.conn.execute(
            """
            INSERT INTO compound_archetypes (
                archetype_id, task_signature, faculty_ids_json,
                adaptation_rules_json, execution_count
            ) VALUES (?, ?, ?, ?, 1)
            ON CONFLICT(task_signature) DO UPDATE SET
                execution_count = execution_count + 1;
            """,
            (arch_id, task_signature, json.dumps(faculty_ids), json.dumps(adaptation_rules or [])),
        )
        self.conn.commit()
        return arch_id

    def close(self) -> None:
        """Close the cortex database connection."""
        try:
            self.conn.close()
        except sqlite3.Error:
            pass
