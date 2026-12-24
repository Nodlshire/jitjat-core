# Changelog

## [2.1.1] - 2026-12-24

### Fixed
* **Cycle-check wildcard safety bug (`jitjat/engine.py`):** Replaced `NOT LIKE` with `INSTR(...) = 0` in the SQL CTE so underscores (`_`) and `%` in `INHIBITS_*` node IDs never silently drop active safety guardrails.
* **In-memory DB initialization (`jitjat/bootstrap.py`, `jitjat/engine.py`):** Added `init_schema_on_connection()` so `JitJatEngine(":memory:")` initializes its own live database instead of discarding an ephemeral one.
* **FTS5 `bm25()` column weight shift (`jitjat/engine.py`):** Corrected weights to `(0.0, 10.0, 5.0, 1.0)` so `UNINDEXED node_id` gets `0.0` instead of `10.0`.
* **Batch upsert duplication (`jitjat/engine.py`):** Switched `batch_insert_nodes` to `ON CONFLICT(node_id) DO UPDATE`, eliminating duplicate FTS5 rows while supporting `surface_aliases` and all v2.1.0 bi-temporal/FadeMem columns.
* **Plasticity accounting & graph sync (`jitjat/plasticity.py`):** Decremented `ltp_micro_units` on `ERR_LOGIC_ASSERT`, quarantined recovered `INHIBITS-*` nodes when polarity returns to `1`, and synced incident `synaptic_hypergraph_edges` plus `INHIBITS` edges.
* **Traversal, capsule budgeting, MCP & SwaT fixes:** Fixed `seed_node_id` polarity, avoided unaggregated `relation_type` under `GROUP BY`, stopped pre-truncating at `limit=8` before QUBO packing, included `[FORBIDDEN: ]` prefix length in token budgeting, stopped `latency_ms` after formatting, returned JSON-RPC `-32600` on missing `id`, and marked `swat_transfer_ledger.status = 'CONSUMED'`.

### Changed (Performance & Cleanup)
* **External-content FTS5 synced by integer `rowid` + triggers (`jitjat/bootstrap.py`):** Eliminated O(N) full-table scans on FTS5 delete/upsert (304x faster at 10k nodes).
* **Pinned SQLite join order (`jitjat/engine.py`):** Used `CROSS JOIN` in `traverse_hypergraph_sql` to stop `GROUP BY n.node_id` from scanning the full nodes table (240.3x faster 2-node walk at 20k nodes).
* **AND-first FTS5 seed lookup with OR fallback (`jitjat/engine.py`).**
* **Global-visited BFS over `data_version`-guarded adjacency cache (`jitjat/engine.py`):** Eliminated diamond-DAG exponential path explosion and repeated SQL sorting.
* **Single-transaction ingest (`jitjat/transducer.py`), cached plasticity connections (`jitjat/plasticity.py`), persistent MCP & bridge engines (`jitjat/cli.py`, `jitjat/bridges.py`).**
* **Removed dead/pointless code:** Dropped dead `_build_bow_vectors`, removed `/dev/shm` JSON write/read/unlink round-trip inside `ElasticJitJatCortex.tier3_hydrate_capsule` (with `0o600` on mounted files), trimmed `SWAT_HEADER_FORMAT` to `!12s64sQI`, avoided full `array('f')` copies in `SwatBus`, cached token sets and BoW vectors, and allocated `dtype=np.float32` directly in `rng.standard_normal`.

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
