# Benchmark Methodology & Honest Trade-Offs

## Reproducing the Benchmark

```bash
jitjat bench
# or
python3 -m jitjat.cli bench --iterations 1000 --receipts BENCHMARK_RECEIPTS.json
```

`jitjat bench` creates 20 synthetic `.SKILL.md` files (totaling 2,780 tokens) in a temporary directory, ingests them into a fresh SQLite WAL hypergraph (`60` nodes, `40` edges), runs 25 warmup queries, and measures 1,000 `query_capsule()` calls. It also verifies that mounting and exiting a `/dev/shm` capsule leaves `0` residual bytes.

---

## Latest Measured Results

Recorded in [BENCHMARK_RECEIPTS.json](../BENCHMARK_RECEIPTS.json):

* **CPU:** `11th Gen Intel(R) Core(TM) i5-1135G7 @ 2.40GHz`
* **RAM:** `15.39 GB`
* **OS / SQLite / Python:** `Linux 7.1.13` / `SQLite 3.51.2` / `Python 3.14.7`
* **Latency:** Avg `0.8021 ms`, P50 `0.7585 ms`, P95 `1.1824 ms`, P99 `1.3150 ms` (target `<= 2.5 ms`)
* **Token Budget:** `0` tokens at rest vs `2,780` flat `.SKILL.md` tokens; `350` max active tokens (`87.41%` reduction)
* **Ephemeral `/dev/shm`:** `0` bytes left after `unlink()`

---

## Honest Trade-Offs & When NOT to Use JITJAT

* **Semantic Synonym Search:** FTS5 uses Porter stemming and BM25 keyword matching, not dense vector embeddings. If queries share zero lexical overlap with node symbols, aliases, or summaries, FTS5 will not match unless aliases are added.
* **Small Single-Skill Prompts:** If your agent only uses 1 to 3 short skills under 350 tokens total, stuffing them directly into the system prompt is simpler and avoids a tool call.
* **Cross-Machine Shared Memory:** `/dev/shm` and SQLite WAL are single-host primitives. Do not use `jitjat-core` as a distributed multi-node database over network filesystems (NFS/SMB).
