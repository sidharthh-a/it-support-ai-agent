"""Deterministic tests for model/data drift monitoring.

No network, no live Gemini calls (see conftest.py), fixed seeds only.
"""
import random
from datetime import datetime, timedelta, timezone

import pytest

from app.models.monitoring import DriftBaseline, InferenceLog
from app.repositories.inference_repository import InferenceRepository
from app.services.drift_service import (
    STATUS_DRIFT,
    STATUS_INSUFFICIENT,
    STATUS_OK,
    STATUS_WARNING,
    centroid,
    cosine_distance,
    compute_drift_report,
    psi_from_samples,
    status_for_score,
)

DIM = 384
NOW = datetime.now(timezone.utc)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _vec(seed: int) -> list:
    rng = random.Random(seed)
    values = [rng.gauss(0.0, 1.0) for _ in range(DIM)]
    norm = sum(v * v for v in values) ** 0.5
    return [v / norm for v in values]


def _blend(a, b, weight):
    values = [(1 - weight) * x + weight * y for x, y in zip(a, b)]
    norm = sum(v * v for v in values) ** 0.5
    return [v / norm for v in values]


def _add_logs(db, count, *, start, minutes, similarity, no_match, embedding, intent="it_support"):
    for i in range(count):
        db.add(InferenceLog(
            created_at=start + timedelta(minutes=minutes * i),
            intent=intent,
            tools_used=["search_documents"],
            top1_similarity=similarity(i),
            mean_similarity=max(0.0, similarity(i) - 0.05),
            no_match=no_match(i),
            grounding_rejected=False,
            latency_ms=900.0,
            query_embedding=embedding(),
        ))
    db.commit()


def _seed_drifted_traffic(db):
    base_center = _vec(1)
    shifted_center = _blend(base_center, _vec(2), 0.45)
    _add_logs(
        db, 40,
        start=NOW - timedelta(days=12), minutes=2,
        similarity=lambda i: 0.78 + 0.002 * (i % 5),
        no_match=lambda i: i % 20 == 0,
        embedding=lambda: base_center,
    )
    _add_logs(
        db, 40,
        start=NOW - timedelta(hours=3), minutes=1,
        similarity=lambda i: 0.38 + 0.004 * (i % 7),
        no_match=lambda i: i % 3 != 0,
        embedding=lambda: shifted_center,
    )


def _login(client):
    res = client.post("/api/v1/auth/login", json={
        "email": "test.user@acme-corp.com", "password": "testadmin123",
    })
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


def _employee_headers(client):
    client.post("/api/v1/auth/register", json={
        "email": "drift.emp@acme-corp.com", "password": "S3curePass!x",
        "full_name": "Drift Employee", "role": "employee", "department": "IT",
    })
    res = client.post("/api/v1/auth/login", json={
        "email": "drift.emp@acme-corp.com", "password": "S3curePass!x",
    })
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


# ---------------------------------------------------------------------------
# PSI
# ---------------------------------------------------------------------------

def test_psi_identical_distribution_is_zero():
    values = [0.6 + 0.01 * i for i in range(60)]
    assert psi_from_samples(values, values) == pytest.approx(0.0, abs=1e-9)


def test_psi_shifted_distribution_flags_drift():
    baseline = [0.80 + 0.001 * i for i in range(50)]
    current = [0.35 + 0.001 * i for i in range(50)]
    score = psi_from_samples(baseline, current)
    assert score is not None and score > 0.25
    assert status_for_score(score, 0.1, 0.25) == STATUS_DRIFT


def test_psi_empty_or_tiny_samples_are_insufficient():
    assert psi_from_samples([], [0.5, 0.6]) is None
    assert psi_from_samples([0.5], []) is None
    assert status_for_score(None, 0.1, 0.25) == STATUS_INSUFFICIENT


# ---------------------------------------------------------------------------
# Centroid cosine distance
# ---------------------------------------------------------------------------

def test_centroid_and_cosine_distance():
    base = [1.0, 0.0, 0.0]
    assert centroid([base, base]) == pytest.approx(base)
    assert cosine_distance(base, base) == pytest.approx(0.0, abs=1e-12)
    assert cosine_distance([1.0, 0.0], [0.0, 1.0]) == pytest.approx(1.0, abs=1e-12)
    assert cosine_distance([], base) is None
    assert centroid([]) is None


def test_centroid_distance_flags_shifted_embeddings():
    base_center = _vec(1)
    shifted_center = _blend(base_center, _vec(2), 0.45)
    distance = cosine_distance(base_center, shifted_center)
    assert distance > 0.1


# ---------------------------------------------------------------------------
# Threshold boundaries
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("score,expected", [
    (0.0, STATUS_OK),
    (0.0999, STATUS_OK),
    (0.1, STATUS_WARNING),
    (0.2499, STATUS_WARNING),
    (0.25, STATUS_DRIFT),
    (1.0, STATUS_DRIFT),
])
def test_threshold_boundaries(score, expected):
    assert status_for_score(score, 0.1, 0.25) == expected


# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------

def test_report_without_logs_is_insufficient(client, db_session):
    headers = _login(client)
    res = client.get("/api/v1/admin/drift", headers=headers)
    assert res.status_code == 200
    data = res.json()
    assert data["overall_status"] == STATUS_INSUFFICIENT
    assert data["baseline"]["source"] == "none"
    assert all(m["status"] == STATUS_INSUFFICIENT for m in data["metrics"])


def test_report_flags_shifted_traffic(client, db_session):
    _seed_drifted_traffic(db_session)
    headers = _login(client)
    res = client.get("/api/v1/admin/drift", headers=headers)
    assert res.status_code == 200
    data = res.json()
    assert data["overall_status"] == STATUS_DRIFT
    assert data["baseline"]["source"] == "first_n_requests"

    by_name = {m["name"]: m for m in data["metrics"]}
    assert by_name["top1_similarity_psi"]["status"] == STATUS_DRIFT
    assert by_name["no_match_rate_change"]["status"] == STATUS_DRIFT
    assert by_name["query_embedding_centroid_distance"]["status"] == STATUS_DRIFT
    assert by_name["top1_similarity_psi"]["baseline_value"] > by_name["top1_similarity_psi"]["current_value"]
    assert len(data["trend"]) >= 1


def test_report_service_is_deterministic(db_session):
    _seed_drifted_traffic(db_session)
    first = compute_drift_report(db_session, 7)
    second = compute_drift_report(db_session, 7)
    strip = lambda report: [(m["name"], m["status"], m["score"]) for m in report["metrics"]]
    assert strip(first) == strip(second)
    assert first["overall_status"] == second["overall_status"]


def test_snapshot_baseline_endpoint(client, db_session):
    _add_logs(
        db_session, 35,
        start=NOW - timedelta(hours=1), minutes=1,
        similarity=lambda i: 0.5, no_match=lambda i: False,
        embedding=lambda: _vec(3),
    )
    headers = _login(client)
    res = client.post("/api/v1/admin/drift/baseline", headers=headers)
    assert res.status_code == 200
    assert res.json()["sample_size"] == 35
    assert db_session.query(DriftBaseline).count() == 1

    report = client.get("/api/v1/admin/drift", headers=headers).json()
    assert report["baseline"]["source"] == "snapshot"


# ---------------------------------------------------------------------------
# Signal logging
# ---------------------------------------------------------------------------

def test_logging_failure_does_not_break_chat(client, monkeypatch):
    def _boom(*args, **kwargs):
        raise RuntimeError("simulated database failure")

    monkeypatch.setattr(InferenceRepository, "create", _boom)
    res = client.post("/api/v1/chat", json={"message": "How do I fix VPN connection timeout issue?"})
    assert res.status_code == 200
    assert len(res.json()["answer"]) > 0


def test_chat_request_writes_inference_log(client, db_session):
    res = client.post("/api/v1/chat", json={"message": "How do I fix VPN connection timeout issue?"})
    assert res.status_code == 200
    rows = db_session.query(InferenceLog).all()
    assert len(rows) == 1
    log = rows[0]
    assert log.intent == "it_support"
    assert log.latency_ms is not None and log.latency_ms >= 0.0
    assert log.tools_used is not None
    assert log.query_embedding is not None
    assert len(list(log.query_embedding)) == DIM


def test_drift_endpoints_require_admin(client):
    headers = _employee_headers(client)
    assert client.get("/api/v1/admin/drift", headers=headers).status_code == 403
    assert client.post("/api/v1/admin/drift/baseline", headers=headers).status_code == 403
    assert client.get("/api/v1/admin/drift").status_code == 401
