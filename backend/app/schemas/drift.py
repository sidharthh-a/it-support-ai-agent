"""Pydantic schemas for the admin drift monitoring API."""
from typing import List, Optional

from pydantic import BaseModel, Field


class DriftMetric(BaseModel):
    detector: str
    name: str
    status: str
    baseline_value: Optional[float] = None
    current_value: Optional[float] = None
    score: Optional[float] = None
    threshold_warning: float
    threshold_drift: float
    baseline_samples: int
    current_samples: int
    unit: str
    message: str


class DriftWindowInfo(BaseModel):
    sample_size: int
    similarity_sample_size: int
    embedding_count: int
    no_match_rate: Optional[float] = None
    source: Optional[str] = None
    created_at: Optional[str] = None
    since: Optional[str] = None
    until: Optional[str] = None


class DriftTrendPoint(BaseModel):
    date: str
    requests: int
    avg_top1_similarity: Optional[float] = None
    no_match_rate: Optional[float] = None


class DriftReport(BaseModel):
    generated_at: str
    window_days: int
    min_samples: int
    overall_status: str
    baseline: DriftWindowInfo
    current: DriftWindowInfo
    metrics: List[DriftMetric] = Field(default_factory=list)
    trend: List[DriftTrendPoint] = Field(default_factory=list)


class BaselineSnapshotResponse(BaseModel):
    status: str
    sample_size: int
    window_days: int
    created_at: str
    message: str


class BaselineStatusResponse(BaseModel):
    source: str
    sample_size: int
    window_days: int
    created_at: Optional[str] = None
