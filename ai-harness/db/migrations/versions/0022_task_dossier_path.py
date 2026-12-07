"""Досье постановки на задаче: каталог документов этапов анализа.

Revision ID: 0022
Revises: 0021
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0022"
down_revision: str | None = "0021"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("task", sa.Column("dossier_path", sa.String(500), nullable=True))


def downgrade() -> None:
    op.drop_column("task", "dossier_path")
