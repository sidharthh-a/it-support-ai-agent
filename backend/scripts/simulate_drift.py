#!/usr/bin/env python3
"""Simulate drift traffic so the Model Health dashboard has something to show.

The script writes two groups of inference logs:

* baseline traffic: on-topic IT queries with high retrieval similarity
* shifted traffic: unrelated topics with low similarity and many no-match hits

Embeddings are synthetic unit vectors (fixed seed), not model output. They
only demonstrate the detector maths. Real deployments fill `inference_logs`
from live chat traffic (see docs/monitoring.md).

Run from the `backend` directory:

    python scripts/simulate_drift.py --reset
"""
import argparse
import json
import math
import os
import random
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.db.base import Base
import app.models  # noqa: F401  register all tables
from app.models.monitoring import DriftBaseline, InferenceLog
from app.services.drift_service import compute_drift_report

DIM = 384


def _unit(vector):
    norm = math.sqrt(sum(x * x for x in vector))
    return [x / norm for x in vector]


def _topic_vector(rng):
    return _unit([rng.gauss(0.0, 1.0) for _ in range(DIM)])


def _blend(primary, secondary, weight):
    return _unit([
        (1.0 - weight) * a + weight * b for a, b in zip(primary, secondary)
    ])


def _noisy(center, rng, sigma):
    vector = [c + rng.gauss(0.0, sigma) for c in center]
    return _unit(vector)


def _clamp(value, low=0.0, high=1.0):
    return max(low, min(high, value))


def _make_logs(count, *, start, step, center, rng, similarity_mean, similarity_sd,
               no_match_prob, intent_mix, reject_prob, latency_mean, latency_sd):
    logs = []
    intents = list(intent_mix.keys())
    weights = list(intent_mix.values())
    for i in range(count):
        similarity = _clamp(rng.gauss(similarity_mean, similarity_sd))
        logs.append(InferenceLog(
            created_at=start + step * i,
            intent=rng.choices(intents, weights=weights, k=1)[0],
            tools_used=["search_documents", "search_tickets"],
            top1_similarity=round(similarity, 4),
            mean_similarity=round(_clamp(similarity - 0.08), 4),
            no_match=rng.random() < no_match_prob,
            grounding_rejected=rng.random() < reject_prob,
            latency_ms=round(max(50.0, rng.gauss(latency_mean, latency_sd)), 2),
            query_embedding=_noisy(center, rng, 0.03),
        ))
    return logs


def main():
    parser = argparse.ArgumentParser(description="Simulate drift traffic and print the drift report.")
    parser.add_argument("--database-url", default="sqlite:///./drift_demo.db")
    parser.add_argument("--baseline-requests", type=int, default=200)
    parser.add_argument("--current-requests", type=int, default=150)
    parser.add_argument("--window-days", type=int, default=7)
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--reset", action="store_true", help="Delete existing logs and baselines first.")
    parser.add_argument("--output", default=None, help="Also write the JSON report to this file.")
    args = parser.parse_args()

    rng = random.Random(args.seed)
    base_topic = _topic_vector(rng)
    other_topic = _topic_vector(rng)
    shifted_topic = _blend(base_topic, other_topic, 0.45)

    now = datetime.now(timezone.utc)
    baseline_start = now - timedelta(days=args.window_days + 3)
    current_start = now - timedelta(hours=2)

    baseline_logs = _make_logs(
        args.baseline_requests,
        start=baseline_start,
        step=timedelta(minutes=3),
        center=base_topic,
        rng=rng,
        similarity_mean=0.78,
        similarity_sd=0.06,
        no_match_prob=0.03,
        intent_mix={"it_support": 0.94, "general": 0.04, "casual": 0.02},
        reject_prob=0.01,
        latency_mean=900,
        latency_sd=180,
    )
    shifted_logs = _make_logs(
        args.current_requests,
        start=current_start,
        step=timedelta(minutes=1),
        center=shifted_topic,
        rng=rng,
        similarity_mean=0.42,
        similarity_sd=0.16,
        no_match_prob=0.68,
        intent_mix={"it_support": 0.70, "general": 0.20, "casual": 0.10},
        reject_prob=0.18,
        latency_mean=1500,
        latency_sd=380,
    )

    engine = create_engine(args.database_url)
    Base.metadata.create_all(bind=engine)
    SessionLocal = sessionmaker(bind=engine)
    db = SessionLocal()
    try:
        if args.reset:
            db.query(InferenceLog).delete()
            db.query(DriftBaseline).delete()
            db.commit()
        db.add_all(baseline_logs)
        db.add_all(shifted_logs)
        db.commit()
        print(
            f"Inserted {len(baseline_logs)} baseline and {len(shifted_logs)} shifted logs "
            f"into {args.database_url}",
            file=sys.stderr,
        )
        report = compute_drift_report(db, args.window_days)
    finally:
        db.close()

    text = json.dumps(report, indent=2, sort_keys=False)
    if args.output:
        with open(args.output, "w", encoding="utf-8") as handle:
            handle.write(text + "\n")
        print(f"Report written to {args.output}", file=sys.stderr)
    print(text)


if __name__ == "__main__":
    main()
