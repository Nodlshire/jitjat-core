# JITJAT Core Architecture (v2.0.0)

**Author:** Stephen Soos  
**License:** Apache 2.0  

---

## 1. Two-Tier JAT / JIT Topology

JITJAT separates long-term symbolic knowledge from short-lived execution payloads:

1. **JAT (Cortical Anchor — SQLite WAL):** Stores nodes, N-ary hyperedges, incidence bindings, and FTS5 lexical entries on disk. Consumes **0 context tokens at rest**.
2. **JIT (Volatile Capsule — `/dev/shm`):** Hydrates only the highest-priority nodes for the current task, clamped strictly to **<= 350 tokens (<= 1,400 chars)**, mounts into POSIX shared memory (falling back to OS temp directory when `/dev/shm` is unavailable), and calls `unlink()` immediately on exit.

---

## 2. N-ary SQLite WAL Hypergraph Schema

Defined in `jitjat/bootstrap.py`:

* `synaptic_hypergraph_nodes`: Stores `FACULTY`, `SPEC`, `INVARIANT`, `TOOL`, `TEST_GATE`, `CONCEPT`, `HEURISTIC`, and `INHIBITS` nodes with SHA-256 content hashes and status flags.
* `synaptic_hypergraph_edges`: Stores typed relations (`REQUIRES`, `ENFORCES`, `TRIGGERS`, `FALSIFIES`, `INHIBITS`, `COMPILES_TO`, `ASSOCIATIVE`), polarity (`1` or `-1`), and bounded weight `weight_w` in `[-1.0, 1.0]`.
* `synaptic_incidence`: Binds arbitrary sets of nodes to hyperedges via `SOURCE_CONJUNCT`, `TARGET_OUTCOME`, `INHIBITOR_GATE`, and `VERIFIER_GATE` roles.
* `synaptic_lexicon_fts`: FTS5 virtual table (`porter unicode61 remove_diacritics 1`) indexing `canonical_symbol`, `surface_aliases`, and `spec_summary`.

All connections enforce `PRAGMA journal_mode = WAL`, `PRAGMA synchronous = NORMAL`, `PRAGMA mmap_size = 268435456` (256 MB), `PRAGMA busy_timeout = 30000`, and `PRAGMA foreign_keys = ON`.

---

## 3. Two-Stage Retrieval & Michelangelo Clamp

Implemented in `jitjat/engine.py` (`JitJatEngine.query_capsule`):

1. **Stage 1 (Lexical Anchor):** Queries `synaptic_lexicon_fts` using BM25 weighting `(10.0, 5.0, 1.0)` to select the top 3 seed nodes.
2. **Stage 2 (Cycle-Safe Recursive CTE):** Walks `synaptic_incidence` and `synaptic_hypergraph_edges` up to `max_hops` (default 3). Prevents infinite loops via path tracking `(',' || path_trace || ',') NOT LIKE ('%,' || target_inc.node_id || ',%')`. Prunes weak edges (`weight_w < 0.15`) while always surfacing inhibitory guardrails (`polarity = -1`).
3. **Michelangelo Clamp:** Formats output lines, prioritizing `INHIBITS` guardrails, and truncates cleanly at **350 tokens / 1,400 characters**.

---

## 4. Three-Tier Progressive Hydration & `/dev/shm` Lifecycle

Implemented in `jitjat/elastic_cortex.py` (`ElasticJitJatCortex`):

* **Tier 1 (`tier1_index_search`):** Pointer lookup returning only IDs, symbols, and maturity stage.
* **Tier 2 (`tier2_timeline_slice`):** Bounded metadata slice without loading procedural payloads.
* **Tier 3 (`tier3_hydrate_capsule` / `mount_capsule`):** Context-managed `/dev/shm` capsule write, read, and guaranteed `unlink()` in `finally:`.

---

## 5. The 4 Bounded Plasticity Laws

Implemented in `jitjat/plasticity.py` (`record_outcome`):

1. **Fault Bifurcation:** `ERR_ENV_TRANSIENT` (network timeouts, 503s) applies zero LTD and leaves weights and failure counts invariant.
2. **Bounded Bayesian-Oja Normalization:**

   $$w = \frac{2.0 + S}{4.0 + S + 3.5 \cdot F} \in [0.0, 1.0]$$

   Asymmetric falsification penalty ($\gamma = 3.5$) penalizes repeated logic errors faster than single passes reward them.
3. **Inhibitory Synapse Inversion:** When `consecutive_failures >= 3` and `w < 0.15`, polarity flips to `-1` and an active `INHIBITS` guardrail node is inserted into `synaptic_hypergraph_nodes`.
4. **Exponential Elastic JAT Contraction:**

   $$\text{JAT\%} = 1.0 + 24.0 \cdot \exp\left(-\frac{\text{LTP}}{250000.0}\right)$$

   Repeated verified passes (`success_count >= 5` and `ltp >= 250000`) promote the pathway to `macro_compiled = 1`.

---

## 6. Zero-Copy POSIX Bus (`jitjat/swat_bus.py`)

`SwatBusController` writes `array('f')` buffers into `/dev/shm` with a fixed binary header containing a 12-byte nonce, SHA-256 payload digest, and float count. `consume_transfer()` verifies the nonce, ledger state, SHA-256 hash, and float count before unlinking the shared-memory file.
