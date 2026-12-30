"""Верификация работы агента внешними оракулами и диалог с человеком посреди прогона.

Проверки (task_check), утверждения с доказательствами (task_claim), открытые
неизвестности (unknown) и вопросы агента к человеку (task_question). Записи
пишет демон после прогона и инструменты агента (harness_check / ask_person);
гейты движка читают их при решении перехода."""

import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from repository.models.base import Base

CHECK_ORIGINS = ("daemon", "agent")
CLAIM_STATUSES = ("verified", "mismatch", "unverified")
CONFIDENCE_LEVELS = ("observed", "derived", "inferred")
UNKNOWN_SEVERITIES = ("low", "medium", "high", "critical")
UNKNOWN_STATUSES = ("open", "investigating", "blocked", "resolved")
QUESTION_STATUSES = ("open", "answered", "expired", "cancelled")


class TaskCheck(Base):
    """Одна программная проверка задачи (сборка, тесты, линт): passed = exit 0
    и ничего не осталось неизвестным. Строки одного прогона объединяет batch_id;
    гейт читает последнюю пачку."""

    __tablename__ = "task_check"
    __table_args__ = (Index("idx_task_check_task", "task_id", "created_at"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    task_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("task.id", ondelete="CASCADE"))
    run_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("task_run.id", ondelete="SET NULL"))
    batch_id: Mapped[uuid.UUID] = mapped_column(default=uuid.uuid4)
    origin: Mapped[str] = mapped_column(String(16))  # daemon | agent
    check: Mapped[str] = mapped_column(String(32))
    title: Mapped[str] = mapped_column(String(200))
    passed: Mapped[bool] = mapped_column(Boolean)
    detail: Mapped[str | None] = mapped_column(Text)  # хвост вывода / причина отказа
    unknowns: Mapped[list | None] = mapped_column(JSONB)  # что не удалось проверить
    claims: Mapped[list | None] = mapped_column(JSONB)  # обязательные утверждения проверки
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    # FNR-22 4.3.2: отчёт и снимки визуальной сверки, версии вложений
    artifacts: Mapped[dict | None] = mapped_column(JSONB)
    # FNR-22 4.2.5: пометка пачки истории («предварительное слияние AH-1», «ветка истории»)
    batch_label: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class TaskClaim(Base):
    """Утверждение агента с доказательствами (file:line) и результатом их проверки."""

    __tablename__ = "task_claim"
    __table_args__ = (Index("idx_task_claim_task", "task_id", "created_at"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    task_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("task.id", ondelete="CASCADE"))
    run_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("task_run.id", ondelete="SET NULL"))
    text: Mapped[str] = mapped_column(Text)
    confidence: Mapped[str] = mapped_column(String(16))  # observed | derived | inferred
    evidence: Mapped[list | None] = mapped_column(JSONB)  # ссылки как их дал агент
    verification: Mapped[list | None] = mapped_column(JSONB)  # [{ref, ok, detail}]
    status: Mapped[str] = mapped_column(String(16))  # verified | mismatch | unverified
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Unknown(Base):
    """Открытый вопрос о системе, который агент не смог закрыть доказательством.
    ✅/done невозможен, пока есть открытые high/critical."""

    __tablename__ = "unknown"
    __table_args__ = (
        Index("idx_unknown_task", "task_id", "status"),
        Index("uq_unknown_task_hash", "task_id", "question_hash", unique=True),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    task_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("task.id", ondelete="CASCADE"))
    run_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("task_run.id", ondelete="SET NULL"))
    question: Mapped[str] = mapped_column(Text)
    question_hash: Mapped[str] = mapped_column(String(64))
    severity: Mapped[str] = mapped_column(String(8))  # low | medium | high | critical
    status: Mapped[str] = mapped_column(String(16), default="open")
    probes: Mapped[list | None] = mapped_column(JSONB)
    evidence_for: Mapped[list | None] = mapped_column(JSONB)
    evidence_against: Mapped[list | None] = mapped_column(JSONB)
    resolution: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class TaskQuestion(Base):
    """Вопрос агента человеку посреди прогона: демон пишет строку, карточка
    показывает, человек отвечает; инструмент агента ждёт ответа до expires_at."""

    __tablename__ = "task_question"
    __table_args__ = (Index("idx_task_question_task", "task_id", "status"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    task_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("task.id", ondelete="CASCADE"))
    run_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("task_run.id", ondelete="SET NULL"))
    agent_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("user.id"))
    # question | command | decision (решение по остановке: варианты исполняет система)
    kind: Mapped[str] = mapped_column(String(16), default="question")
    question: Mapped[str] = mapped_column(Text)
    choices: Mapped[list | None] = mapped_column(JSONB)
    # варианты решения: [{label, effect, action}] — choices хранит те же подписи (0040)
    options: Mapped[list | None] = mapped_column(JSONB)
    recommended: Mapped[int | None] = mapped_column(SmallInteger)  # номер варианта с нуля
    status: Mapped[str] = mapped_column(String(16), default="open")
    answer: Mapped[str | None] = mapped_column(Text)
    # для kind=command: разрешение (allow) и «всегда разрешать» такую команду
    allow: Mapped[bool | None] = mapped_column(Boolean)
    always: Mapped[bool | None] = mapped_column(Boolean)
    answered_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("user.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    answered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
