"""Внешние оракулы и диалог с человеком: программные проверки, утверждения с
доказательствами, открытые неизвестности, вопросы агента; счётчик стагнации задачи."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision = "0021"
down_revision = "0020"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "task_check",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "task_id",
            pg.UUID(as_uuid=True),
            sa.ForeignKey("task.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "run_id",
            pg.UUID(as_uuid=True),
            sa.ForeignKey("task_run.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("batch_id", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("origin", sa.String(16), nullable=False),
        sa.Column("check", sa.String(32), nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("passed", sa.Boolean(), nullable=False),
        sa.Column("detail", sa.Text(), nullable=True),
        sa.Column("unknowns", pg.JSONB(), nullable=True),
        sa.Column("claims", pg.JSONB(), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )
    op.create_index("idx_task_check_task", "task_check", ["task_id", "created_at"])

    op.create_table(
        "task_claim",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "task_id",
            pg.UUID(as_uuid=True),
            sa.ForeignKey("task.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "run_id",
            pg.UUID(as_uuid=True),
            sa.ForeignKey("task_run.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("confidence", sa.String(16), nullable=False),
        sa.Column("evidence", pg.JSONB(), nullable=True),
        sa.Column("verification", pg.JSONB(), nullable=True),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )
    op.create_index("idx_task_claim_task", "task_claim", ["task_id", "created_at"])

    op.create_table(
        "unknown",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "task_id",
            pg.UUID(as_uuid=True),
            sa.ForeignKey("task.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "run_id",
            pg.UUID(as_uuid=True),
            sa.ForeignKey("task_run.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("question", sa.Text(), nullable=False),
        sa.Column("question_hash", sa.String(64), nullable=False),
        sa.Column("severity", sa.String(8), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="open"),
        sa.Column("probes", pg.JSONB(), nullable=True),
        sa.Column("evidence_for", pg.JSONB(), nullable=True),
        sa.Column("evidence_against", pg.JSONB(), nullable=True),
        sa.Column("resolution", sa.Text(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )
    op.create_index("idx_unknown_task", "unknown", ["task_id", "status"])
    op.create_index("uq_unknown_task_hash", "unknown", ["task_id", "question_hash"], unique=True)

    op.create_table(
        "task_question",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "task_id",
            pg.UUID(as_uuid=True),
            sa.ForeignKey("task.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "run_id",
            pg.UUID(as_uuid=True),
            sa.ForeignKey("task_run.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("agent_id", pg.UUID(as_uuid=True), sa.ForeignKey("user.id"), nullable=True),
        sa.Column("kind", sa.String(16), nullable=False, server_default="question"),
        sa.Column("question", sa.Text(), nullable=False),
        sa.Column("choices", pg.JSONB(), nullable=True),
        sa.Column("status", sa.String(16), nullable=False, server_default="open"),
        sa.Column("answer", sa.Text(), nullable=True),
        sa.Column("allow", sa.Boolean(), nullable=True),
        sa.Column("always", sa.Boolean(), nullable=True),
        sa.Column("answered_by", pg.UUID(as_uuid=True), sa.ForeignKey("user.id"), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("answered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("idx_task_question_task", "task_question", ["task_id", "status"])

    # стагнация задачи: подряд идущие прогоны без изменения состояния
    op.add_column(
        "task", sa.Column("stall_count", sa.SmallInteger(), nullable=False, server_default="0")
    )
    op.add_column("task", sa.Column("progress_fingerprint", sa.String(64), nullable=True))


def downgrade() -> None:
    op.drop_column("task", "progress_fingerprint")
    op.drop_column("task", "stall_count")
    op.drop_index("idx_task_question_task", table_name="task_question")
    op.drop_table("task_question")
    op.drop_index("uq_unknown_task_hash", table_name="unknown")
    op.drop_index("idx_unknown_task", table_name="unknown")
    op.drop_table("unknown")
    op.drop_index("idx_task_claim_task", table_name="task_claim")
    op.drop_table("task_claim")
    op.drop_index("idx_task_check_task", table_name="task_check")
    op.drop_table("task_check")
