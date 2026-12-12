"""Deterministic model and data drift detection.

All math is plain Python (no numpy, no scipy, no randomness) so results are
reproducible and easy to review:

* Population Stability Index (PSI) on the top-1 similarity distribution.
* Cosine distance between query-embedding centroids (baseline vs current).
* Behaviour rates: no-match, intent mix, grounding rejections, latency p50/p95.

The baseline is either the first N requests before the current window or an
admin-created snapshot (``DriftBaseline``). The current window is the last
``DRIFT_WINDOW_DAYS`` days. Small samples never crash: they return
``insufficient_data``.
"""
import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.logging import logger
from app.repositories.inference_repository import InferenceRepository

STATUS_OK = "ok"
STATUS_WARNING = "warning"
STATUS_DRIFT = "drift"
STATUS_INSUFFICIENT = "insufficient_data"

STATUS_ORDER = {STATUS_OK: 0, STATUS_INSUFFICIENT: 0, STATUS_WARNING: 1, STATUS_DRIFT: 2}

# Limits keep a huge production table from loading into memory at once.
WINDOW_ROW_LIMIT = 5000
EMBEDDING_SAMPLE_LIMIT = 500
PSI_EPSILON = 1e-6


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(value: datetime) -> datetime:
    """SQLite returns naive datetimes; treat them as UTC."""
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def _num(value: Optional[float], digits: int = 4) -> Optional[float]:
    return None if value is None else round(float(value), digits)


# ---------------------------------------------------------------------------
# Pure math helpers
# ---------------------------------------------------------------------------

def mean(values: Sequence[float]) -> Optional[float]:
    if not values:
        return None
    return sum(float(v) for v in values) / len(values)


def percentile(values: Sequence[float], pct: float) -> Optional[float]:
    """Linear-interpolated percentile (pct in 0..100)."""
    if not values:
        return None
    ordered = sorted(float(v) for v in values)
    if len(ordered) == 1:
        return ordered[0]
    rank = (len(ordered) - 1) * (float(pct) / 100.0)
    low = int(math.floor(rank))
    high = int(math.ceil(rank))
    if low == high:
        return ordered[low]
    return ordered[low] + (ordered[high] - ordered[low]) * (rank - low)


def histogram_edges(values: Sequence[float], bins: int = 10) -> List[float]:
    """Bins derived from the baseline sample; degenerate spread is widened."""
    if not values:
        return []
    bins = max(2, int(bins))
    low = min(float(v) for v in values)
    high = max(float(v) for v in values)
    if high - low < 1e-9:
        low -= 0.5
        high += 0.5
    step = (high - low) / bins
    edges = [low + step * i for i in range(bins)]
    edges.append(high)
    return edges


def proportions(values: Sequence[float], edges: Sequence[float]) -> List[float]:
    """Share of values per bin. The last bin includes its upper edge."""
    if not edges or len(edges) < 2:
        return []
    bins = len(edges) - 1
    counts = [0] * bins
    total = 0
    for value in values:
        v = float(value)
        for i in range(bins):
            upper = edges[i + 1]
            if (v < upper) or (i == bins - 1 and v <= upper):
                counts[i] += 1
                total += 1
                break
    if total == 0:
        return []
    return [c / total for c in counts]


def population_stability_index(
    baseline_props: Sequence[float],
    current_props: Sequence[float],
    epsilon: float = PSI_EPSILON,
) -> Optional[float]:
    """PSI between two proportion vectors. 0 = identical, 0.25+ = drift."""
    if not baseline_props or not current_props:
        return None
    if len(baseline_props) != len(current_props):
        return None
    score = 0.0
    for base, cur in zip(baseline_props, current_props):
        b = max(float(base), epsilon)
        c = max(float(cur), epsilon)
        score += (c - b) * math.log(c / b)
    return score


def psi_from_samples(
    baseline_values: Sequence[float],
    current_values: Sequence[float],
    bins: int = 10,
) -> Optional[float]:
    if not baseline_values or not current_values:
        return None
    edges = histogram_edges(baseline_values, bins)
    return population_stability_index(
        proportions(baseline_values, edges), proportions(current_values, edges)
    )


def centroid(vectors: Iterable[Optional[Sequence[float]]]) -> Optional[List[float]]:
    valid = [list(v) for v in vectors if v is not None and len(v) > 0]
    if not valid:
        return None
    dim = len(valid[0])
    valid = [v for v in valid if len(v) == dim]
    if not valid:
        return None
    sums = [0.0] * dim
    for vector in valid:
        for i, value in enumerate(vector):
            sums[i] += float(value)
    count = len(valid)
    return [total / count for total in sums]


def cosine_distance(a: Optional[Sequence[float]], b: Optional[Sequence[float]]) -> Optional[float]:
    if not a or not b or len(a) != len(b):
        return None
    dot = norm_a = norm_b = 0.0
    for x, y in zip(a, b):
        x = float(x)
        y = float(y)
        dot += x * y
        norm_a += x * x
        norm_b += y * y
    if norm_a <= 0.0 or norm_b <= 0.0:
        return None
    return 1.0 - dot / (math.sqrt(norm_a) * math.sqrt(norm_b))


def status_for_score(
    score: Optional[float], warning_threshold: float, drift_threshold: float
) -> str:
    if score is None:
        return STATUS_INSUFFICIENT
    if score >= float(drift_threshold):
        return STATUS_DRIFT
    if score >= float(warning_threshold):
        return STATUS_WARNING
    return STATUS_OK


# ---------------------------------------------------------------------------
# Summaries
# ---------------------------------------------------------------------------

@dataclass
class InferenceSignal:
    """Signals collected during one chat request (never raises)."""

    intent: str = "unknown"
    tools_used: List[str] = field(default_factory=list)
    query_embedding: Optional[List[float]] = None
    top1_similarity: Optional[float] = None
    mean_similarity: Optional[float] = None
    no_match: bool = False
    grounding_rejected: bool = False
    latency_ms: Optional[float] = None


def summarize(
    logs: Sequence[Any],
    embeddings: Sequence[Tuple[datetime, Any]],
    bins: int = 10,
) -> Dict[str, Any]:
    """Deterministic summary of one window of inference logs."""
    total = len(logs)
    similarities = [
        float(log.top1_similarity) for log in logs if log.top1_similarity is not None
    ]
    latencies = [float(log.latency_ms) for log in logs if log.latency_ms is not None]

    intent_counts: Dict[str, int] = {}
    for log in logs:
        intent_counts[log.intent or "unknown"] = intent_counts.get(log.intent or "unknown", 0) + 1

    no_match_count = sum(1 for log in logs if log.no_match)
    rejected_count = sum(1 for log in logs if log.grounding_rejected)

    domain = [None if vec is None else list(vec) for _, vec in embeddings]
    report_centroid = centroid(domain)

    edges = histogram_edges(similarities, bins) if similarities else []

    return {
        "generated_at": _utcnow().isoformat(),
        "sample_size": total,
        "embedding_count": len([v for v in domain if v]),
        "embedding_centroid": report_centroid,
        "similarity_sample_size": len(similarities),
        "similarity_mean": _num(mean(similarities)),
        "similarity_values": [round(v, 6) for v in similarities],
        "similarity_edges": [_num(e, 6) for e in edges],
        # PSI bins are recomputed against the baseline edges at report time.
        "no_match_rate": _num(no_match_count / total) if total else None,
        "grounding_rejection_rate": _num(rejected_count / total) if total else None,
        "intent_mix": {
            k: _num(v / total) for k, v in sorted(intent_counts.items())
        } if total else {},
        "latency_sample_size": len(latencies),
        "latency_p50_ms": _num(percentile(latencies, 50), 2),
        "latency_p95_ms": _num(percentile(latencies, 95), 2),
    }


def _window_metadata(summary: Dict[str, Any], extra: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    data = {
        "sample_size": summary.get("sample_size", 0),
        "similarity_sample_size": summary.get("similarity_sample_size", 0),
        "embedding_count": summary.get("embedding_count", 0),
        "no_match_rate": summary.get("no_match_rate"),
    }
    if extra:
        data.update(extra)
    return data


def _metric(
    detector: str,
    name: str,
    status: str,
    baseline_value: Optional[float],
    current_value: Optional[float],
    score: Optional[float],
    warning_threshold: float,
    drift_threshold: float,
    baseline_samples: int,
    current_samples: int,
    unit: str,
    message: str,
) -> Dict[str, Any]:
    return {
        "detector": detector,
        "name": name,
        "status": status,
        "baseline_value": _num(baseline_value),
        "current_value": _num(current_value),
        "score": _num(score),
        "threshold_warning": warning_threshold,
        "threshold_drift": drift_threshold,
        "baseline_samples": baseline_samples,
        "current_samples": current_samples,
        "unit": unit,
        "message": message,
    }


def _enough(samples: int) -> bool:
    return samples >= int(settings.DRIFT_MIN_SAMPLES)


def _status(
    score: Optional[float],
    warning_threshold: float,
    drift_threshold: float,
    baseline_samples: int,
    current_samples: int,
) -> str:
    if not _enough(baseline_samples) or not _enough(current_samples):
        return STATUS_INSUFFICIENT
    return status_for_score(score, warning_threshold, drift_threshold)


def _build_metrics(baseline: Dict[str, Any], current: Dict[str, Any]) -> List[Dict[str, Any]]:
    metrics: List[Dict[str, Any]] = []
    bins = int(settings.DRIFT_PSI_BINS)

    # 1. Embedding drift — centroid cosine distance
    base_centroid = baseline.get("embedding_centroid")
    cur_centroid = current.get("embedding_centroid")
    distance = cosine_distance(base_centroid, cur_centroid)
    base_emb = int(baseline.get("embedding_count") or 0)
    cur_emb = int(current.get("embedding_count") or 0)
    if distance is not None and _enough(base_emb) and _enough(cur_emb):
        emb_status = status_for_score(
            distance, settings.DRIFT_EMBEDDING_WARNING, settings.DRIFT_EMBEDDING_DRIFT
        )
    else:
        emb_status = STATUS_INSUFFICIENT
    metrics.append(_metric(
        detector="embedding",
        name="query_embedding_centroid_distance",
        status=emb_status,
        baseline_value=0.0 if base_centroid else None,
        current_value=distance,
        score=distance,
        warning_threshold=settings.DRIFT_EMBEDDING_WARNING,
        drift_threshold=settings.DRIFT_EMBEDDING_DRIFT,
        baseline_samples=base_emb,
        current_samples=cur_emb,
        unit="cosine_distance",
        message=(
            "Distance between the baseline and current mean query embedding. "
            "0 = same topics, higher = users ask about different things."
        ),
    ))

    # 2. Retrieval quality drift — PSI on top-1 similarity
    base_sims = list(baseline.get("similarity_values") or [])
    cur_sims = list(current.get("similarity_values") or [])
    base_edges = list(baseline.get("similarity_edges") or [])
    psi: Optional[float] = None
    if base_sims and cur_sims:
        if len(base_edges) < 2:
            base_edges = histogram_edges(base_sims, bins)
        psi = population_stability_index(
            proportions(base_sims, base_edges), proportions(cur_sims, base_edges)
        )
    base_sim_n = len(base_sims)
    cur_sim_n = len(cur_sims)
    metrics.append(_metric(
        detector="retrieval",
        name="top1_similarity_psi",
        status=_status(
            psi, settings.DRIFT_PSI_WARNING, settings.DRIFT_PSI_DRIFT, base_sim_n, cur_sim_n
        ),
        baseline_value=mean(base_sims),
        current_value=mean(cur_sims),
        score=psi,
        warning_threshold=settings.DRIFT_PSI_WARNING,
        drift_threshold=settings.DRIFT_PSI_DRIFT,
        baseline_samples=base_sim_n,
        current_samples=cur_sim_n,
        unit="psi",
        message=(
            "Population Stability Index of the top-1 retrieval similarity. "
            "PSI >= 0.1 warns, PSI >= 0.25 means drift."
        ),
    ))

    # 3. No-match rate — absolute change in percentage points
    base_nm = baseline.get("no_match_rate")
    cur_nm = current.get("no_match_rate")
    nm_score = abs(cur_nm - base_nm) if (cur_nm is not None and base_nm is not None) else None
    base_n = int(baseline.get("sample_size") or 0)
    cur_n = int(current.get("sample_size") or 0)
    metrics.append(_metric(
        detector="behavior",
        name="no_match_rate_change",
        status=_status(
            nm_score, settings.DRIFT_RATE_WARNING, settings.DRIFT_RATE_DRIFT, base_n, cur_n
        ),
        baseline_value=base_nm,
        current_value=cur_nm,
        score=nm_score,
        warning_threshold=settings.DRIFT_RATE_WARNING,
        drift_threshold=settings.DRIFT_RATE_DRIFT,
        baseline_samples=base_n,
        current_samples=cur_n,
        unit="absolute_change",
        message=(
            "Share of requests with no relevant knowledge-base match. "
            "A big change can mean a new topic or a broken retriever."
        ),
    ))

    # 4. Intent mix — PSI over intent shares
    base_mix = dict(baseline.get("intent_mix") or {})
    cur_mix = dict(current.get("intent_mix") or {})
    keys = sorted(set(base_mix) | set(cur_mix))
    intent_psi: Optional[float] = None
    if base_mix and cur_mix and keys:
        intent_psi = population_stability_index(
            [base_mix.get(k, 0.0) for k in keys],
            [cur_mix.get(k, 0.0) for k in keys],
        )
    metrics.append(_metric(
        detector="behavior",
        name="intent_mix_psi",
        status=_status(
            intent_psi, settings.DRIFT_PSI_WARNING, settings.DRIFT_PSI_DRIFT, base_n, cur_n
        ),
        # For readability, baseline/current show the IT-support share.
        baseline_value=base_mix.get("it_support"),
        current_value=cur_mix.get("it_support"),
        score=intent_psi,
        warning_threshold=settings.DRIFT_PSI_WARNING,
        drift_threshold=settings.DRIFT_PSI_DRIFT,
        baseline_samples=base_n,
        current_samples=cur_n,
        unit="psi",
        message=(
            "PSI of the intent mix (casual / general / it_support / ambiguous). "
            "Baseline and current values show the IT-support share."
        ),
    ))

    # 5. Grounding rejection rate
    base_gr = baseline.get("grounding_rejection_rate")
    cur_gr = current.get("grounding_rejection_rate")
    gr_score = abs(cur_gr - base_gr) if (cur_gr is not None and base_gr is not None) else None
    metrics.append(_metric(
        detector="behavior",
        name="grounding_rejection_rate_change",
        status=_status(
            gr_score, settings.DRIFT_RATE_WARNING, settings.DRIFT_RATE_DRIFT, base_n, cur_n
        ),
        baseline_value=base_gr,
        current_value=cur_gr,
        score=gr_score,
        warning_threshold=settings.DRIFT_RATE_WARNING,
        drift_threshold=settings.DRIFT_RATE_DRIFT,
        baseline_samples=base_n,
        current_samples=cur_n,
        unit="absolute_change",
        message=(
            "Share of answers where the grounding validator rejected the LLM text "
            "and the deterministic fallback was used."
        ),
    ))

    # 6. Latency p50 / p95 — relative change
    for key, label in (("latency_p50_ms", "p50"), ("latency_p95_ms", "p95")):
        base_lat = baseline.get(key)
        cur_lat = current.get(key)
        relative: Optional[float] = None
        if base_lat and cur_lat is not None and float(base_lat) > 0:
            relative = (float(cur_lat) - float(base_lat)) / float(base_lat)
        base_lat_n = int(baseline.get("latency_sample_size", base_n) or 0)
        cur_lat_n = int(current.get("latency_sample_size", cur_n) or 0)
        metrics.append(_metric(
            detector="latency",
            name=f"latency_{label}_ms_relative_change",
            status=_status(
                relative,
                settings.DRIFT_LATENCY_WARNING,
                settings.DRIFT_LATENCY_DRIFT,
                base_lat_n,
                cur_lat_n,
            ),
            baseline_value=base_lat,
            current_value=cur_lat,
            score=relative,
            warning_threshold=settings.DRIFT_LATENCY_WARNING,
            drift_threshold=settings.DRIFT_LATENCY_DRIFT,
            baseline_samples=base_lat_n,
            current_samples=cur_lat_n,
            unit="relative_change",
            message=(
                f"Relative change of the {label} end-to-end agent latency. "
                "0.25 = 25% slower, 0.5 = 50% slower."
            ),
        ))

    return metrics


def build_trend(logs: Sequence[Any], window_days: int) -> List[Dict[str, Any]]:
    """Per-day averages for the dashboard line chart."""
    buckets: Dict[str, Dict[str, Any]] = {}
    horizon = (_utcnow() - timedelta(days=int(window_days))).date()
    for log in logs:
        day = _as_utc(log.created_at).date()
        if day < horizon:
            continue
        key = day.isoformat()
        bucket = buckets.setdefault(key, {"similarities": [], "no_match": 0, "requests": 0})
        if log.top1_similarity is not None:
            bucket["similarities"].append(float(log.top1_similarity))
        bucket["no_match"] += 1 if log.no_match else 0
        bucket["requests"] += 1

    trend = []
    for key in sorted(buckets):
        bucket = buckets[key]
        trend.append({
            "date": key,
            "requests": bucket["requests"],
            "avg_top1_similarity": _num(mean(bucket["similarities"])),
            "no_match_rate": _num(bucket["no_match"] / bucket["requests"]) if bucket["requests"] else None,
        })
    return trend


# ---------------------------------------------------------------------------
# Public service API
# ---------------------------------------------------------------------------

def _load_windows(db: Session, window_days: int):
    now = _utcnow()
    since = now - timedelta(days=int(window_days))
    repo = InferenceRepository(db)

    current_logs = repo.get_window_logs(since, WINDOW_ROW_LIMIT)
    current_embeddings = repo.get_window_embeddings(since, EMBEDDING_SAMPLE_LIMIT)
    current = summarize(current_logs, current_embeddings, int(settings.DRIFT_PSI_BINS))

    snapshot = repo.get_latest_baseline()
    if snapshot is not None:
        baseline = dict(snapshot.payload or {})
        source = "snapshot"
        created_at = _as_utc(snapshot.created_at).isoformat()
    else:
        baseline_logs = repo.get_logs_before(since, int(settings.DRIFT_BASELINE_SIZE))
        baseline_embeddings = repo.get_embeddings_before(since, EMBEDDING_SAMPLE_LIMIT)
        baseline = summarize(
            baseline_logs, baseline_embeddings, int(settings.DRIFT_PSI_BINS)
        )
        source = "first_n_requests"
        created_at = None

    return current, current_logs, baseline, source, created_at, since


def compute_drift_report(db: Session, window_days: Optional[int] = None) -> Dict[str, Any]:
    """Return all detector results, the overall status and the daily trend."""
    days = int(window_days or settings.DRIFT_WINDOW_DAYS)
    current, current_logs, baseline, source, created_at, since = _load_windows(db, days)

    metrics = _build_metrics(baseline, current)

    statuses = [m["status"] for m in metrics]
    if all(s == STATUS_INSUFFICIENT for s in statuses):
        overall = STATUS_INSUFFICIENT
    else:
        overall = max(
            (s for s in statuses if s != STATUS_INSUFFICIENT),
            key=lambda s: STATUS_ORDER.get(s, 0),
            default=STATUS_OK,
        )

    return {
        "generated_at": _utcnow().isoformat(),
        "window_days": days,
        "min_samples": int(settings.DRIFT_MIN_SAMPLES),
        "overall_status": overall,
        "baseline": _window_metadata(
            baseline,
            {
                "source": source if baseline.get("sample_size") else "none",
                "created_at": created_at,
            },
        ),
        "current": _window_metadata(
            current,
            {"since": since.isoformat(), "until": _utcnow().isoformat()},
        ),
        "metrics": metrics,
        "trend": build_trend(current_logs, days),
    }


def build_baseline_snapshot(db: Session, window_days: Optional[int] = None) -> Dict[str, Any]:
    """Summarise the current window; used by the admin snapshot endpoint."""
    days = int(window_days or settings.DRIFT_WINDOW_DAYS)
    current, _logs, _baseline, _source, _created, _since = _load_windows(db, days)
    return current


def record_inference_signal(db: Session, signal: InferenceSignal) -> None:
    """Persist one signal row. Never raises: chat must keep working."""
    try:
        InferenceRepository(db).create(
            intent=signal.intent,
            tools_used=signal.tools_used,
            top1_similarity=signal.top1_similarity,
            mean_similarity=signal.mean_similarity,
            no_match=signal.no_match,
            grounding_rejected=signal.grounding_rejected,
            latency_ms=signal.latency_ms,
            query_embedding=signal.query_embedding,
        )
    except Exception as exc:  # pragma: no cover - defensive path covered by tests
        logger.warning(
            "Inference signal logging failed (%s); chat response is unaffected",
            type(exc).__name__,
        )
        try:
            db.rollback()
        except Exception:
            pass
