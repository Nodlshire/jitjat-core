# Changelog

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
