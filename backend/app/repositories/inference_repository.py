"""Data access for inference logs and drift baselines."""
from datetime import datetime
from typing import Any, Dict, List, Optional, Sequence, Tuple

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.monitoring import DriftBaseline, InferenceLog


class InferenceRepository:
    def __init__(self, db: Session):
        self.db = db

    # ------------------------------------------------------------------
    # Inference logs
    # ------------------------------------------------------------------
    def create(
        self,
        intent: str,
        tools_used: Optional[List[str]] = None,
        top1_similarity: Optional[float] = None,
        mean_similarity: Optional[float] = None,
        no_match: bool = False,
        grounding_rejected: bool = False,
        latency_ms: Optional[float] = None,
        query_embedding: Optional[Sequence[float]] = None,
        created_at: Optional[datetime] = None,
    ) -> InferenceLog:
        log = InferenceLog(
            intent=intent or "unknown",
            tools_used=list(tools_used or []),
            top1_similarity=top1_similarity,
            mean_similarity=mean_similarity,
            no_match=bool(no_match),
            grounding_rejected=bool(grounding_rejected),
            latency_ms=latency_ms,
            query_embedding=list(query_embedding) if query_embedding is not None else None,
        )
        if created_at is not None:
            log.created_at = created_at
        self.db.add(log)
        self.db.commit()
        self.db.refresh(log)
        return log

    def get_window_logs(
        self, since: datetime, limit: int = 5000
    ) -> List[InferenceLog]:
        stmt = (
            select(InferenceLog)
            .where(InferenceLog.created_at >= since)
            .order_by(InferenceLog.created_at.asc())
            .limit(limit)
        )
        return list(self.db.execute(stmt).scalars().all())

    def get_window_embeddings(
        self, since: datetime, limit: int = 500
    ) -> List[Tuple[datetime, Any]]:
        """Return (created_at, embedding) pairs only — avoids loading wide rows."""
        stmt = (
            select(InferenceLog.created_at, InferenceLog.query_embedding)
            .where(InferenceLog.created_at >= since)
            .where(InferenceLog.query_embedding.isnot(None))
            .order_by(InferenceLog.created_at.asc())
            .limit(limit)
        )
        return [(row[0], row[1]) for row in self.db.execute(stmt).all()]

    def get_logs_before(
        self, before: datetime, limit: int
    ) -> List[InferenceLog]:
        """Oldest `limit` logs recorded before the current window."""
        stmt = (
            select(InferenceLog)
            .where(InferenceLog.created_at < before)
            .order_by(InferenceLog.created_at.asc())
            .limit(limit)
        )
        return list(self.db.execute(stmt).scalars().all())

    def get_embeddings_before(
        self, before: datetime, limit: int = 500
    ) -> List[Tuple[datetime, Any]]:
        stmt = (
            select(InferenceLog.created_at, InferenceLog.query_embedding)
            .where(InferenceLog.created_at < before)
            .where(InferenceLog.query_embedding.isnot(None))
            .order_by(InferenceLog.created_at.asc())
            .limit(limit)
        )
        return [(row[0], row[1]) for row in self.db.execute(stmt).all()]

    def count(self) -> int:
        return int(self.db.execute(select(func.count(InferenceLog.id))).scalar_one())

    # ------------------------------------------------------------------
    # Drift baselines
    # ------------------------------------------------------------------
    def create_baseline(
        self,
        payload: Dict[str, Any],
        sample_size: int,
        window_days: int,
        created_by_id: Optional[int] = None,
    ) -> DriftBaseline:
        baseline = DriftBaseline(
            payload=payload,
            sample_size=sample_size,
            window_days=window_days,
            created_by_id=created_by_id,
        )
        self.db.add(baseline)
        self.db.commit()
        self.db.refresh(baseline)
        return baseline

    def get_latest_baseline(self) -> Optional[DriftBaseline]:
        stmt = select(DriftBaseline).order_by(DriftBaseline.created_at.desc(), DriftBaseline.id.desc()).limit(1)
        return self.db.execute(stmt).scalars().first()

    def delete_baselines(self) -> int:
        rows = self.db.execute(select(DriftBaseline)).scalars().all()
        for row in rows:
            self.db.delete(row)
        self.db.commit()
        return len(rows)
