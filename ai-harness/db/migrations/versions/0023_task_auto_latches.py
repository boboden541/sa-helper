"""Защёлки автозеркала на задаче (анти-цикл авто-переходов).

Revision ID: 0023
Revises: 0022
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0023"
down_revision: str | None = "0022"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("task", sa.Column("auto_latches", JSONB, nullable=True))


def downgrade() -> None:
    op.drop_column("task", "auto_latches")
