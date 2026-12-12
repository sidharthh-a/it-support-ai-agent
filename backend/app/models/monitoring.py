"""Model / data drift monitoring ORM models.

`InferenceLog` stores one anonymised signal row per chat request (no message
text, no user id). `DriftBaseline` stores an admin-created snapshot of the
baseline statistics used by the drift detectors.
"""
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column
from pgvector.sqlalchemy import Vector

from app.db.base import Base
from app.models.knowledge import compile_vector_sqlite  # noqa: F401  SQLite TEXT shim


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class InferenceLog(Base):
    """One row per chat request: retrieval, behaviour and latency signals."""

    __tablename__ = "inference_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False, index=True
    )

    # Chosen intent: casual | general | it_support | ambiguous
    intent: Mapped[str] = mapped_column(String(32), nullable=False, default="unknown")
    # Names of the tools that ran (search_tickets, search_documents, ...)
    tools_used: Mapped[Optional[List[str]]] = mapped_column(JSON, nullable=True)

    # Retrieval quality (vector results only, score = 1 - cosine distance)
    top1_similarity: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    mean_similarity: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    no_match: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    # Grounding validator rejected the LLM answer and the deterministic
    # fallback was used instead.
    grounding_rejected: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    latency_ms: Mapped[Optional[float]] = mapped_column(Float, nullable=True)

    # Query embedding (384-dim, reused from the retrieval call — not recomputed)
    query_embedding = mapped_column(Vector(384), nullable=True)


class DriftBaseline(Base):
    """Admin snapshotted baseline statistics (see drift_service.build_snapshot)."""

    __tablename__ = "drift_baselines"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )
    created_by_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    sample_size: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    window_days: Mapped[int] = mapped_column(Integer, nullable=False, default=7)
    payload: Mapped[Dict[str, Any]] = mapped_column(JSON, nullable=False)
