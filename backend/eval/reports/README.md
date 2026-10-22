# Retrieval eval reports

Ad-hoc runs land here and are gitignored. **`baseline.json` is explicitly allowed
by .gitignore, but is only supplied after a real measurement.** The current
checkout has no committed baseline; headline metrics are not independently
verified here and baseline-guard tests skip.

## Why the baseline is committed

A retrieval metric quoted without a measurement attached cannot be checked. The
tracked baseline makes "Hit@3 is 92.7%" answerable in one command: it records the
numbers *and* the provenance that produced them — eval-set SHA-256, git SHA,
retrieval path, top-k, embedding target, resolved vector backend.

`tests/test_rag_baseline_guard.py` compares against `latest.json` when a fresh
measurement is present. Without that file it only validates the recorded
baseline; it does not run retrieval. A real regression gate must generate a
fresh comparable run and check it against the approved baseline.

## Producing / refreshing it

Requires a configured embedding channel and a user with an indexed knowledge base.

```bash
# Dense single-query path — the atomic capability, and what the headline cites
python -m backend.eval.rag_recall --top-k 8 \
    --output-csv backend/eval/reports/baseline.csv
# → writes baseline.csv (per-query detail, ignored)
#   and baseline.json (headline + provenance, tracked)

# Full production path (multi-query fan-out + RRF + dedup + rerank), for contrast
python -m backend.eval.rag_recall --top-k 8 --via drill \
    --output-csv backend/eval/reports/fused.csv
```

Refresh the baseline deliberately, in its own commit, when the eval set or
retrieval config changes — the diff then shows which metric moved and why.

## Reading the numbers honestly

- **Hit rate saturates.** At K≥5 every query hits, so quote
  `hit_rate_wilson95_lower` (≈0.935 at 55/55), not a bare 100%. Wilson is used
  rather than the normal approximation because the latter has zero width at p=1 —
  precisely where this data sits.
- **Relevance is a keyword proxy**, not exhaustive per-chunk IR labels. Deltas
  across retrieval changes are meaningful; absolute values less so.
- **Latency is the retrieval hop only** — query embedding + vector search. It
  excludes fusion, dedup, rerank and generation, so it is not an end-to-end number.
- **Not comparable to the other two metric systems.** `rag_metrics.py` (online
  health gauges) and the RAGAS-style synthetic eval live on different scales; see
  CLAUDE.md. The synthetic set's hit rate is structurally ~1.0 (questions are
  generated *from* retrieved chunks) and must not be cited as retrieval quality.
