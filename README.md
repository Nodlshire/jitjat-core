# JITJAT Core v2.1.0

[![License: Apache 2.0](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)
[![Python: 3.10+](https://img.shields.io/badge/python-3.10+-green.svg)](https://www.python.org/)
[![Dependencies: Zero External](https://img.shields.io/badge/Dependencies-Zero%20External-orange.svg)](#engineering-properties)
[![Retrieval SLA: <2.5ms](https://img.shields.io/badge/Retrieval%20SLA-%3C%202.5ms-brightgreen.svg)](#verified-benchmark-results)

**Sub-2.5ms Memory-Mapped Cognitive Hypergraph Substrate for Autonomous AI.**

JITJAT replaces static `.SKILL.md` prompt dumps with an embedded SQLite WAL N-ary hypergraph and FTS5 lexical index. Skills, invariants, and MCP tool schemas stay at **0 tokens at rest** on disk and hydrate on demand into **<= 350-token Michelangelo capsules** in volatile `/dev/shm` memory.

---

## Architecture Overview

```
                     +---------------------------------------+
                     |   Claude Code / Cursor / Antigravity  |
                     |   Windsurf / Codex / Copilot / Hermes |
                     +-------------------+-------------------+
                                         | stdio JSON-RPC (jitjat mcp) or CLI
                                         v
+-----------------------------------------------------------------------------+
|                        JITJAT Core Engine (Python Stdlib)                   |
|                                                                             |
|  1. Transducer (jitjat/transducer.py)                                       |
|     Ingests .SKILL.md & MCP JSON -> N-ary hypergraph tuples + FTS5 index    |
|                                                                             |
|  2. Two-Stage Retrieval (jitjat/engine.py)                                  |
|     Stage 1: FTS5 BM25 anchor -> Stage 2: Cycle-safe recursive CTE walk     |
|     Output clamped strictly to <= 350 tokens (<= 1,400 chars)               |
|                                                                             |
|  3. Bounded Plasticity (jitjat/plasticity.py)                               |
|     Fault Bifurcation | Bayesian-Oja | INHIBITS Inversion | JAT Contraction |
+----------------------+------------------------------------+-----------------+
                       |                                    |
                       v                                    v
        +-----------------------------+      +-----------------------------+
        | SQLite WAL + 256MB mmap     |      | Volatile /dev/shm Capsules  |
        | synaptic_hypergraph_nodes   |      | Mounted for execution turn  |
        | synaptic_hypergraph_edges   |      | Unlinked immediately after  |
        | synaptic_incidence + FTS5   |      | 0 persistent scratch bytes  |
        +-----------------------------+      +-----------------------------+
```

---

## 60-Second Quickstart

```bash
git clone https://github.com/Nodlshire/jitjat-core.git
cd jitjat-core
pip install -e .

# 1. Initialize a local SQLite WAL hypergraph
jitjat init --db cortex.db

# 2. Compile .SKILL.md files or MCP JSON schemas into 0-token-at-rest tuples
jitjat ingest ./skills --db cortex.db

# 3. Retrieve a <= 350-token Michelangelo capsule in < 2.5ms
jitjat query "sql audit snapshot" --db cortex.db

# 4. Run the reproducible Michelangelo Benchmark
jitjat bench
```

---

## Verified Benchmark Results

Measured locally with `jitjat bench` on `11th Gen Intel(R) Core(TM) i5-1135G7 @ 2.40GHz`, `15.39 GB RAM`, `Linux 7.1.13`, `SQLite 3.51.2`, `Python 3.14.7`. Full machine-readable telemetry is stored in [BENCHMARK_RECEIPTS.json](BENCHMARK_RECEIPTS.json).

| Metric | Flat `.SKILL.md` (20 files) | JITJAT Core v2.1.0 |
|---|---|---|
| Tokens at rest | 2,780 tokens | **0 tokens** |
| Active turn tokens | 2,780 tokens | **230 tokens** (`91.73%` reduction) |
| Retrieval latency (P50) | Linear prompt scan | **1.0866 ms** (Avg: `1.1581 ms`, P99: `1.8932 ms`) |
| Post-execution `/dev/shm` residue | N/A | **0 bytes** |
| External dependencies | Prompt loader / vector DB | **0 (Python stdlib + SQLite WAL; optional `numpy` extras)** |

---

## Engineering Properties

* **Zero External Dependencies:** Pure Python 3.10+ standard library and built-in `sqlite3` with FTS5. No Docker, no Redis, no vector database daemon.
* **Air-Gap and Local-First:** Runs entirely on local disk and `/dev/shm` with zero network calls and zero embedding API spend.
* **Deterministic Latency:** Indexed FTS5 BM25 + cycle-safe recursive CTE traversal stays under the 2.5ms SLA without stochastic embedding variance.
* **Works With Any LLM or Harness:** Ships with a stdlib JSON-RPC stdio MCP server (`jitjat mcp`) and CLI (`jitjat`).

---

## Optional Extras (v2.1.0)

* **QUBO / PLdSB Capsule Packer:** `pip install -e ".[quantum]"` installs `numpy>=1.24.0` for type-aware Heated-dSB / PLdSB packing (`jitjat query --qubo`). Without `numpy`, JITJAT automatically falls back to the pure-stdlib greedy packer.
* **Framework Bridges:** `pip install -e ".[bridges]"` installs optional support for `HermesJitJatBridge`, `LangGraphJitJatRetriever`, and `CrewAIJitJatMiddleware` (`jitjat/bridges.py`).
* **Standalone MCP Entry Point:** `jitjat-mcp --db cortex.db` launches the stdio JSON-RPC 2.0 MCP server.
* **Observability CLI:** `jitjat trace "<query>"` inspects latency, BM25 scores, FadeMem decay weights, and excluded superseded nodes; `jitjat diff` compares deterministic JSONL snapshots.

---

## Documentation

* [Architecture Specification](ARCHITECTURE.md)
* [Coding Tool Integrations (Claude Code, Cursor, Antigravity, Windsurf, Codex, Copilot, Hermes)](docs/INTEGRATIONS.md)
* [Benchmark Methodology & Trade-offs](docs/BENCHMARKS.md)
* [Security Policy](SECURITY.md)
* [Contributing Guidelines](CONTRIBUTING.md)
* [Changelog](CHANGELOG.md)
