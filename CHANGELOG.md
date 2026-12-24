# Changelog

## [2.1.0] - 2026-12-24

### Added
* **Optional NumPy QUBO / PLdSB Capsule Packer (`jitjat/qubo.py`):** Ported Heated-dSB type-aware capsule packing with optional Phase-Leading Discrete Simulated Bifurcation (PLdSB), duplicate suppression, `INHIBITS`/`INVARIANT` pinning, and automatic pure-stdlib greedy fallback when `numpy` is not installed. Exposed `use_qubo` in `JitJatEngine.query_capsule(...)`.
* **Bi-Temporal Superseding & FadeMem Decay (`jitjat/bootstrap.py`, `jitjat/engine.py`):** Added backward-compatible node columns (`track`, `entity_key`, `valid_from`, `valid_until`, `superseded_by`, `access_count`, `decay_half_life_days`), `entity_key` conflict resolution, `supersede_node(...)`, and adaptive recency/frequency decay with infinite half-life immunity for `polarity = -1` (`INHIBITS`) nodes.
* **Observability CLI (`jitjat/cli.py`):** Added `jitjat trace` (latency, BM25, FadeMem weight, excluded temporal nodes, packer used) and `jitjat diff` (snapshot export and deterministic JSONL diff).
* **Standalone MCP Entry Point (`pyproject.toml`, `jitjat/cli.py`):** Added `jitjat-mcp = "jitjat.cli:mcp_main"` console script and optional extras (`quantum`, `bridges`).
* **Framework Bridges (`jitjat/bridges.py`):** Added dependency-light `HermesJitJatBridge`, `LangGraphJitJatRetriever`, and `CrewAIJitJatMiddleware`.
* **Hygiene & Tests:** Expanded `.gitignore` to `*.db*` and added `tests/test_v21_upgrades.py`.

## [2.0.0] - 2026-12-08

### Added
* **N-ary SQLite WAL Hypergraph (`jitjat/bootstrap.py`, `jitjat/engine.py`):** Replaced legacy tables with `synaptic_hypergraph_nodes`, `synaptic_hypergraph_edges`, `synaptic_incidence`, and FTS5 `synaptic_lexicon_fts` with two-stage BM25 + cycle-safe recursive CTE retrieval.
* **Michelangelo Capsules & `/dev/shm` Lifecycle (`jitjat/elastic_cortex.py`):** Enforced `<= 350`-token (`<= 1,400`-char) clamping, 3-tier progressive hydration, and context-managed `/dev/shm` mounting with guaranteed `unlink()`.
* **Inbound `.SKILL.md` & MCP Transducer (`jitjat/transducer.py`):** Deterministic compiler converting Markdown skills and MCP tool schemas into zero-token-at-rest hypergraph tuples while preserving Hebbian weights on re-compile.
* **4 Bounded Plasticity Laws (`jitjat/plasticity.py`):** Fault Bifurcation, Bayesian-Oja normalization, `INHIBITS` polarity inversion, and exponential JAT contraction.
* **Zero-Copy POSIX Bus (`jitjat/swat_bus.py`):** Stdlib `array('f')` + SHA-256 verified `/dev/shm` transfer bus.
* **CLI & Stdlib MCP Server (`jitjat/cli.py`):** Added `jitjat init`, `ingest`, `query`, `bench`, and `mcp` stdio JSON-RPC 2.0 server.
* **Test Suite & Documentation:** Added 16 pytest tests in `tests/`, `ARCHITECTURE.md`, `docs/INTEGRATIONS.md`, `docs/BENCHMARKS.md`, `SECURITY.md`, `CONTRIBUTING.md`, and refreshed `README.md`.

### Removed
* Legacy `willow_*` tables, nested duplicate clone, and hardcoded local machine paths.
