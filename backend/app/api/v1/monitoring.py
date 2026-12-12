"""Admin-only model health / drift monitoring endpoints."""
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.deps import require_roles
from app.core.security import ROLE_ADMIN
from app.db.session import get_db
from app.models.user import User
from app.repositories.inference_repository import InferenceRepository
from app.schemas.drift import BaselineSnapshotResponse, DriftReport
from app.services.drift_service import build_baseline_snapshot, compute_drift_report

router = APIRouter()


@router.get("/drift", response_model=DriftReport)
def get_drift_report(
    window_days: Optional[int] = Query(default=None, ge=1, le=90),
    current_user: User = Depends(require_roles(ROLE_ADMIN)),
    db: Session = Depends(get_db),
):
    """Baseline vs current drift detectors for the last `window_days` days."""
    return compute_drift_report(db, window_days)


@router.post("/drift/baseline", response_model=BaselineSnapshotResponse)
def snapshot_drift_baseline(
    window_days: Optional[int] = Query(default=None, ge=1, le=90),
    current_user: User = Depends(require_roles(ROLE_ADMIN)),
    db: Session = Depends(get_db),
):
    """Freeze the current window as the new drift baseline."""
    days = int(window_days or settings.DRIFT_WINDOW_DAYS)
    snapshot = build_baseline_snapshot(db, days)
    sample_size = int(snapshot.get("sample_size") or 0)
    if sample_size == 0:
        raise HTTPException(
            status_code=400,
            detail="No inference logs in the current window; nothing to snapshot.",
        )

    baseline = InferenceRepository(db).create_baseline(
        payload=snapshot,
        sample_size=sample_size,
        window_days=days,
        created_by_id=current_user.id,
    )
    return BaselineSnapshotResponse(
        status="ok",
        sample_size=sample_size,
        window_days=days,
        created_at=baseline.created_at.astimezone(timezone.utc).isoformat()
        if baseline.created_at.tzinfo
        else baseline.created_at.replace(tzinfo=timezone.utc).isoformat(),
        message="Current window saved as the drift baseline.",
    )
