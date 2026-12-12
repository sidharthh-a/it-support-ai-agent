"""Add inference_logs and drift_baselines tables (model drift monitoring)

Revision ID: 005_model_monitoring
Revises: 004_ticket_comments
Create Date: 2026-12-12
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from pgvector.sqlalchemy import Vector

revision: str = "005_model_monitoring"
down_revision: Union[str, None] = "004_ticket_comments"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "inference_logs",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("intent", sa.String(length=32), nullable=False),
        sa.Column("tools_used", sa.JSON(), nullable=True),
        sa.Column("top1_similarity", sa.Float(), nullable=True),
        sa.Column("mean_similarity", sa.Float(), nullable=True),
        sa.Column("no_match", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("grounding_rejected", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("latency_ms", sa.Float(), nullable=True),
        sa.Column("query_embedding", Vector(dim=384), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_inference_logs_id"), "inference_logs", ["id"], unique=False)
    op.create_index(
        op.f("ix_inference_logs_created_at"), "inference_logs", ["created_at"], unique=False
    )

    op.create_table(
        "drift_baselines",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by_id", sa.Integer(), nullable=True),
        sa.Column("sample_size", sa.Integer(), nullable=False),
        sa.Column("window_days", sa.Integer(), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.ForeignKeyConstraint(["created_by_id"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_drift_baselines_id"), "drift_baselines", ["id"], unique=False)


def downgrade() -> None:
    op.drop_index(op.f("ix_drift_baselines_id"), table_name="drift_baselines")
    op.drop_table("drift_baselines")
    op.drop_index(op.f("ix_inference_logs_created_at"), table_name="inference_logs")
    op.drop_index(op.f("ix_inference_logs_id"), table_name="inference_logs")
    op.drop_table("inference_logs")
