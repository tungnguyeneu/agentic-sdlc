"""The launcher each run uses: `local` (subprocess) or `docker` (container).

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-01 20:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("run") as batch:
        batch.add_column(sa.Column("launcher", sa.String(length=16), nullable=False, server_default="docker"))


def downgrade() -> None:
    with op.batch_alter_table("run") as batch:
        batch.drop_column("launcher")
