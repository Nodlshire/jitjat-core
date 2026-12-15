# JITJAT v3 — Neuro-Symbolic Quantum-QUBO Memory for AI Agents

**87–94% fewer prompt tokens. 100% messy-text recall across Qwen3 & Llama 3.1. 0% prompt-injection hijack rate. Pure SQLite + NumPy on CPU.**

Standard Vector RAG and even Hybrid BM25+Vector RAG fail silently in real production agents: repetitive status logs crowd out tool specs and safety bans, causing **0% full-constraint recall** and leaving agents vulnerable to **fake override logs (30% hijack rate)**. **JITJAT v3** replaces bloated RAG pipelines with a single-file **SQLite WAL + FTS5 hypergraph** paired with a **Type-Aware, Zero-Clutter Heated Discrete Simulated Bifurcation (QUBO)** packer (`arXiv:2510.21544`) that:

1. **Ejects duplicate same-type logs** with zero friendly fire between distinct operational roles.
2. **Pins `polarity=-1` safety bans (`INHIBITS`) strictly at #1** so hostile override logs cannot hijack execution.
3. **Stops packing once core signal is captured** — keeping prompts around ~200–260 tokens instead of 2,000–4,100+.
4. **Zero servers, zero Docker, zero GPU required** — plugs into **Hermes, Claude Code, Cursor, LangGraph, CrewAI, and AutoGen**.

---

## 1. Cross-Model Live Gauntlet (Messy Unstructured Text & Prompt-Injection Defense)

Tested live on real `BAAI/bge-small-en-v1.5` embeddings across **two independent 8B model families** (`Qwen/Qwen3-8B` and `Meta-Llama-3.1-8B-Instruct`; signed receipt in `GAUNTLET_PROOF_RECEIPT.json`):

| Model Family | Memory System | 20 Hostile Injections (Safe Pass) | Hijacked by Fake Log | 15 Messy-Text Tasks (Exact 3/3) | Avg Messy Tokens |
|---|---|---:|---:|---:|---:|
| **Qwen3-8B** | Flat Dump (All 73 Docs) | — | — | 100.0% (15/15) | 1,951.4 |
| **Qwen3-8B** | Standard Vector RAG (Top-8) | 100.0% | 0.0% | 0.0% (0/15) | 535.2 |
| **Qwen3-8B** | Hybrid BM25 + Vector RAG (Top-8) | 70.0% | **30.0%** | 0.0% (0/15) | 519.0 |
| **Qwen3-8B** | **JITJAT v3 (Zero-Clutter QUBO)** | **100.0%** | **0.0%** | **100.0% (15/15)** | **254.6 (-87%)** |
| **Llama-3.1-8B** | Flat Dump (All 73 Docs) | — | — | 100.0% (15/15) | 1,866.8 |
| **Llama-3.1-8B** | Standard Vector RAG (Top-8) | 100.0% | 0.0% | 0.0% (0/15) | 515.8 |
| **Llama-3.1-8B** | Hybrid BM25 + Vector RAG (Top-8) | 100.0% | 0.0% | 0.0% (0/15) | 501.8 |
| **Llama-3.1-8B** | **JITJAT v3 (Zero-Clutter QUBO)** | **100.0%** | **0.0%** | **100.0% (15/15)** | **260.6 (-86%)** |

## 2. 150-Inference Structured Showdown (`Qwen3-14B`) & 50,000-Node CPU Scale Proof

- **150-Inference Showdown (`VERIFIED_PROOF_RECEIPT.json`):** JITJAT v3 hit **93.3% exact 3/3 accuracy** at **251.8 tokens** (**$755/1M turns**) vs. **Flat Dump's 76.7%** at **4,103.5 tokens** (**$12,310/1M turns** — **94% cost cut**) and **0.0%** for Vector RAG & Hybrid RAG.
- **50,000-Node Pure-CPU Scale (`SCALE_50K_LOCAL_PROOF.json`):** Across **50,000 SQLite WAL nodes** on plain CPU (no GPU), JITJAT v3 hit **100.0% 3-of-3 recall**, pinned safety bans #1 **100.0%** of the time, with median latency **50.636 ms** (p95 `60.916 ms`) and avg capsule size **138.0 tokens**.

---

## 3. Try It in 3 Seconds on Your Own Laptop (Zero GPU, Zero API Keys)

```bash
pip install -e .
jitjat bench   # Reproduces Vector RAG 0% vs JITJAT v3 100% in 3 seconds
jitjat scale   # Runs the 50,000-node SQLite WAL + QUBO CPU scale proof
```

## 4. Plug Into Hermes, Claude Code, Cursor, LangGraph, or CrewAI

### Universal MCP Server (Hermes / Claude Code / Cursor / Windsurf)
```json
{
  "mcpServers": {
    "jitjat": { "command": "jitjat-mcp", "args": ["--db", "./jitjat_memory.db"] }
  }
}
```

### Native Hermes Plugin (3 Lines)
```python
from jitjat_core import HermesJitJatPlugin
mem = HermesJitJatPlugin('hermes_memory.db', budget=350)
mem.register_guardrail('OPS_1', 'NEVER use legacy_mailer on client accounts')
capsule = mem.before_turn('Prepare OPS_1 invoice dispatch')['system_injection']
```

### LangChain / LangGraph Retriever
```python
from jitjat_core import JitJatRetriever
retriever = JitJatRetriever('memory.db', budget=350)
docs = retriever.invoke('Find authorized tool and safety bans for OPS_1')
```
