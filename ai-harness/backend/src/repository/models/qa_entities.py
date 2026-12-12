"""QA-пробы конвейера: реестр ресурсов и стековые операции (СТ FNR_18 4.2.1/4.2.5)."""

import uuid
from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from repository.models.base import Base

_QA_KINDS = ("container", "stack", "database", "image", "demo_data")
_QA_REAPERS = ("run_close", "nightly", "manual")
_STACK_OPS = ("restart_daemon",)
_STACK_OP_OPEN = ("requested", "deferred", "executing")
_STACK_OP_ALL = _STACK_OP_OPEN + ("done", "failed", "expired")


class QaResource(Base):
    """Запись реестра ресурсов проб: одно создание агента — одна строка.

    run_id пустеет при удалении прогона (ON DELETE SET NULL) — запись с пустым
    прогоном и без отметки уборки отбирает ночной дозор; удаление задачи сносит
    записи (CASCADE). Пара «тип + ссылка» уникальна: повторная регистрация того
    же ресурса обновляет запись, дубля нет (СТ §4.2.1.2 п.3)."""

    __tablename__ = "qa_resource"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    run_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("task_run.id", ondelete="SET NULL"), index=True
    )
    task_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("task.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(16))
    ref: Mapped[str] = mapped_column(String(500))
    note: Mapped[str | None] = mapped_column(String(500))
    registered_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    reaped_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    reaped_by: Mapped[str | None] = mapped_column(String(16))

    __table_args__ = (
        UniqueConstraint("kind", "ref", name="uq_qa_resource_kind_ref"),
        CheckConstraint(
            "kind IN ('container', 'stack', 'database', 'image', 'demo_data')",
            name="ck_qa_resource_kind",
        ),
        CheckConstraint(
            "(reaped_at IS NULL AND reaped_by IS NULL) "
            "OR (reaped_at IS NOT NULL AND reaped_by IS NOT NULL)",
            name="ck_qa_resource_reaped",
        ),
        CheckConstraint(
            "reaped_by IS NULL OR reaped_by IN ('run_close', 'nightly', 'manual')",
            name="ck_qa_resource_reaped_by",
        ),
        Index(
            "idx_qa_resource_open",
            "registered_at",
            postgresql_where=text("reaped_at IS NULL"),
        ),
    )


class QaStackOp(Base):
    """Стековая операция (окно рестарта, СТ §4.2.5): легальный запрос операции
    над живым стеком из отчёта QA; исполняет демон при пустом конвейере.
    Одновременно не более одной незавершённой операции на задачу
    (частичный уникальный индекс). Переходы состояний — только вперёд по
    requested → deferred → executing → done/failed; deferred → expired;
    переходы из терминальных и executing → requested запрещены."""

    __tablename__ = "qa_stack_op"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    task_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("task.id", ondelete="CASCADE"))
    run_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("task_run.id", ondelete="SET NULL"))
    op: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(16), default="requested")
    note: Mapped[str | None] = mapped_column(String(500))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), onupdate=func.now()
    )
    executed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint("op IN ('restart_daemon')", name="ck_qa_stack_op_op"),
        CheckConstraint(
            "status IN ('requested', 'deferred', 'executing', 'done', 'failed', 'expired')",
            name="ck_qa_stack_op_status",
        ),
        Index(
            "uq_qa_stack_op_open",
            "task_id",
            unique=True,
            postgresql_where=text("status IN ('requested', 'deferred', 'executing')"),
        ),
    )
