"""Human requests (approval_request) and the PR URL on work items (M6).

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-01 09:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "approval_request",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("run_id", sa.Integer(), nullable=False),
        sa.Column("stage", sa.String(length=32), nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("requested_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("decided_by", sa.String(length=100), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("decision", sa.String(length=32), nullable=True),
        sa.Column("comment", sa.Text(), nullable=True),
        sa.Column("reentry_stage", sa.String(length=32), nullable=True),
        sa.Column("decision_data", sa.JSON(), nullable=True),
        sa.ForeignKeyConstraint(["run_id"], ["run.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_approval_request_status_expires_at", "approval_request", ["status", "expires_at"])
    op.create_index("ix_approval_request_run_id", "approval_request", ["run_id"])
    with op.batch_alter_table("work_item") as batch:
        batch.add_column(sa.Column("pr_url", sa.String(length=1000), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("work_item") as batch:
        batch.drop_column("pr_url")
    op.drop_index("ix_approval_request_run_id", table_name="approval_request")
    op.drop_index("ix_approval_request_status_expires_at", table_name="approval_request")
    op.drop_table("approval_request")
