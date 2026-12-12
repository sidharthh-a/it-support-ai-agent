# Model & Data Drift Monitoring

The platform logs one small, anonymised signal row per chat request and
compares a **baseline window** with the **current window** (last
`DRIFT_WINDOW_DAYS` days, default 7). Detectors are plain Python — PSI,
centroid cosine distance, rates and percentiles — so results are deterministic
and reproducible.

Admins see the result on **Model Health** (`/model-health`) and at
`GET /api/v1/admin/drift`.

## What is logged (table `inference_logs`)

| Column | Meaning |
| :--- | :--- |
| `intent` | Chosen intent: `casual`, `general`, `it_support`, `ambiguous` |
| `tools_used` | Names of the tools that ran (`search_documents`, `search_tickets`, …) |
| `top1_similarity` | Best vector retrieval score for this request (`1 - cosine distance`) |
| `mean_similarity` | Mean of the returned vector scores |
| `no_match` | `true` when no relevant evidence was found (no docs, or best score below `0.35` and no text fallback) |
| `grounding_rejected` | `true` when the grounding validator rejected the LLM answer and the deterministic fallback was used |
| `latency_ms` | End-to-end agent time in milliseconds (excludes HTTP overhead) |
| `query_embedding` | The 384-dim query vector from the retrieval call (not recomputed) |
| `created_at` | UTC timestamp |

No message text and no user id are stored. The embedding is derived data, so
treat the table with the same care as any other internal telemetry.

Logging is **non-blocking**. `record_inference_signal()` wraps the insert in
`try/except` and rolls back on failure. A logging error never raises to the
chat endpoint and never changes the answer.

## Detectors

Each detector returns `{ detector, name, status, baseline_value,
current_value, score, threshold_warning, threshold_drift, baseline_samples,
current_samples, unit, message }`. `status` is `ok`, `warning`, `drift` or
`insufficient_data`.

| Metric | What it measures | Score | Warn / drift |
| :--- | :--- | :--- | :--- |
| `query_embedding_centroid_distance` | Distance between the mean query embeddings of both windows. Shifts in what users ask about. | Cosine distance of the two centroids | `0.05` / `0.15` |
| `top1_similarity_psi` | PSI of the top-1 similarity distribution. Shifts in retrieval confidence. | PSI (10 bins from the baseline) | `0.10` / `0.25` |
| `no_match_rate_change` | Change in the share of requests with no relevant match. New topics or a broken retriever. | Absolute change (percentage points) | `0.05` / `0.15` |
| `intent_mix_psi` | PSI of the intent mix. Different traffic mix. Baseline/current values show the IT-support share. | PSI | `0.10` / `0.25` |
| `grounding_rejection_rate_change` | Change in answers rejected by the grounding validator. | Absolute change | `0.05` / `0.15` |
| `latency_p50_ms_relative_change` | Relative change of the median agent latency. | `(current - baseline) / baseline` | `0.25` / `0.50` |
| `latency_p95_ms_relative_change` | Relative change of the p95 agent latency. | Same | `0.25` / `0.50` |

`overall_status` is the worst non-insufficient status. A metric with fewer
than `DRIFT_MIN_SAMPLES` (default 30) requests in either window returns
`insufficient_data`; it never divides by zero and never crashes.

### How the windows are picked

* **Baseline** — the latest admin snapshot (`POST /api/v1/admin/drift/baseline`)
  if one exists. Otherwise the first `DRIFT_BASELINE_SIZE` (default 200)
  requests recorded before the current window.
* **Current** — requests from the last `DRIFT_WINDOW_DAYS` days.

When a snapshot exists it stays fixed until an admin takes a new one. Take a
new snapshot after an intended change (new embedding model, new knowledge
base, new prompt) so the old baseline does not report expected drift.

### PSI in one paragraph

Split the baseline top-1 similarity into 10 bins, then count the share of
current scores in the same bins. PSI is
`Σ (current_share - baseline_share) · ln(current_share / baseline_share)`.
Identical distributions give 0. Values from `0.1` mean "watch this" and
`0.25` mean "the distribution moved".

## Configuration

All values are environment variables with defaults in `app/core/config.py`:

```
DRIFT_WINDOW_DAYS=7
DRIFT_BASELINE_SIZE=200
DRIFT_MIN_SAMPLES=30
DRIFT_PSI_BINS=10
DRIFT_PSI_WARNING=0.1
DRIFT_PSI_DRIFT=0.25
DRIFT_EMBEDDING_WARNING=0.05
DRIFT_EMBEDDING_DRIFT=0.15
DRIFT_RATE_WARNING=0.05
DRIFT_RATE_DRIFT=0.15
DRIFT_LATENCY_WARNING=0.25
DRIFT_LATENCY_DRIFT=0.5
```

Startup validation rejects a drift threshold that is not greater than its
warning threshold.

## License plate check

Dashboard cards and the table show baseline vs current per metric, status
badges, the daily trend of top-1 similarity and no-match rate, and a clear
"not enough data" message when a window is below the minimum sample size.

## Demo data without real traffic

`backend/scripts/simulate_drift.py` writes a normal baseline set and a
shifted set (unrelated topics, lower similarity, more no-match hits) into
any database, then prints the real drift report:

```bash
cd backend
python scripts/simulate_drift.py --reset
```

The script uses synthetic embeddings with a fixed seed. They demonstrate the
detectors, not the quality of the embedding model.

## Limitations (say these in an interview)

1. **No ground-truth labels.** Drift shows that the input or output
   distribution changed, not that answers became wrong. A shift can be
   harmless new traffic.
2. **Drift is a signal, not proof.** Thresholds are heuristics. PSI and
   centroid distance detect change, not degradation. Use them to start an
   investigation, not to page automatically.
3. **The baseline ages.** An old snapshot hides gradual drift, and a
   snapshot taken too early captures unrepresentative traffic. Baseline
   quality is a human decision.
4. **Latency and embeddings are proxies.** Latency is agent time only and
   includes retrieval and LLM calls; a slow external service can look like
   model drift. Central metrics also depend on the knowledge base staying
   stable.
5. **Sampling caps.** The report reads at most 5000 rows per window and 500
   embeddings. Very high traffic is sampled, not exhaustively counted.
