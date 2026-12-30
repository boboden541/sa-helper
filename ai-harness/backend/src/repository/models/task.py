"""Задача и её агрегаты: чеклисты, связи, теги, исполнители, артефакты, ветки, прогоны."""

import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from repository.models.base import Base


class Task(Base):
    __tablename__ = "task"
    __table_args__ = (
        Index("idx_task_status", "project_id", "status_key"),
        Index("idx_task_story", "story_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    # каскад от проекта: удаление проекта уносит задачи (СТ FNR_17 §4.7.1, AH-298);
    # story_id ниже — без каскада: защитная сетка В-1 (чужие задачи в историях
    # блокируют удаление, отвязывает сценарий 4.7.3)
    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("project.id", ondelete="CASCADE"))
    code: Mapped[str] = mapped_column(String(16), unique=True)
    task_type_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("task_type.id"))
    title: Mapped[str] = mapped_column(String(64))
    description_md: Mapped[str] = mapped_column(Text)
    status_key: Mapped[str] = mapped_column(String(32))
    flow_version_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("flow_version.id"))
    priority: Mapped[str] = mapped_column(String(8))
    story_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("task.id"))
    author_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("user.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    reserved_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("user.id"))
    reserved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    psi_path: Mapped[str | None] = mapped_column(
        String(500)
    )  # путь сохранения psi.md истории (null — дефолт)
    # целевой репозиторий в мультирепозитории проекта (относительный путь)
    repo_path: Mapped[str | None] = mapped_column(String(200))
    # досье постановки: каталог документов этапов (task.md, concept.md,
    # system_requirements.md…) относительно корня проекта; путь сообщает агент
    # первого этапа, следующие этапы получают его в контексте прогона
    dossier_path: Mapped[str | None] = mapped_column(String(500))
    retry_count: Mapped[int] = mapped_column(SmallInteger, default=0)
    rework_count: Mapped[int] = mapped_column(SmallInteger, default=0)
    m4_count: Mapped[int] = mapped_column(SmallInteger, default=0)
    blocked_reason: Mapped[str | None] = mapped_column(Text)
    # Версия эталона постановки (решение владельца 03.11.2026): растёт при
    # каждом изменении содержания описания; для истории — ещё при изменении
    # состава/постановки детей. План (чеклист) устарел ⟺
    # checklist.source_ref_version < task.ref_version
    ref_version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    # sha256 описания из БД — машинная проверка «эталон менялся» без парсинга
    ref_hash: Mapped[str | None] = mapped_column(String(64))
    # правило, которым задача вошла в blocked (M4/M5/RUN_LIMIT/AUTO_BLOCK…):
    # зеркалу M2 нужен источник блокера — из blocked историю поднимает только
    # «детский» M5 (инцидент VITRINA-1: самоблок не воскресает сам)
    blocked_rule: Mapped[str | None] = mapped_column(String(16))
    # этап, на котором задачу остановили: решение человека возвращает её туда (0040)
    blocked_from: Mapped[str | None] = mapped_column(String(32))
    # момент последнего выхода из blocked (человек разобрался): счётчик
    # daemon.max_runs_per_task считается по прогонам позже этого момента
    runs_reset_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # валидация тестового стенда (ФТ-FNR14-05)
    stand_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    stand_health_status: Mapped[str | None] = mapped_column(String(16))
    # стагнация: отпечаток прогресса (HEAD + содержимое незакоммиченных файлов
    # воркtree) и число подряд идущих прогонов без единого изменения состояния
    stall_count: Mapped[int] = mapped_column(SmallInteger, default=0, server_default="0")
    progress_fingerprint: Mapped[str | None] = mapped_column(String(64))
    # изыскание (0039): отпечаток заметок досье и прогоны подряд «только заметки»
    notes_fingerprint: Mapped[str | None] = mapped_column(String(64))
    notes_streak: Mapped[int] = mapped_column(SmallInteger, default=0, server_default="0")
    # защёлки автозеркала: {«<из>→<в>»: {fp, armed, notified}} — ребро не
    # применяется повторно при тех же фактах (анти-цикл); сбрасывается при
    # любом не-автоматическом переходе задачи
    auto_latches: Mapped[dict | None] = mapped_column(JSONB)
    # отложенное слияние (концепт «печать» 13.12): VERIFIED-отчёт принят, но
    # merge в основной checkout не удался (грязная копия/конфликт) — прогон
    # не сгорает, очередь демона повторяет слияние каждый тик
    merge_pending_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # дозор циклов (концепт «печать» 13.12): подряд идущие возвраты с
    # верификации без продуктовой дельты; порог — daemon.loop_watchdog_cycles
    empty_cycles: Mapped[int] = mapped_column(SmallInteger, default=0, server_default="0")
    # стоп-кран проверок (FNR_19 4.1.3): подряд красные пачки программных
    # проверок с явным провалом; порог — daemon.check_fail_limit; зелёная
    # пачка и снятие блокировки человеком обнуляют
    check_fail_streak: Mapped[int] = mapped_column(SmallInteger, default=0, server_default="0")
    # охват файлов (FNR-22 4.6.2): шаблоны путей, которые задача будет менять;
    # у истории — её зона (4.6.4)
    file_scope: Mapped[list | None] = mapped_column(JSONB)


class Checklist(Base):
    __tablename__ = "checklist"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    task_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("task.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(16))  # developer|reviewer|tester|psi
    # какой версией эталона постановки план заверен (см. task.ref_version):
    # psi — ставится регистрацией версии документа; остальные — обновлением
    # чеклиста. План устарел ⟺ значение меньше task.ref_version
    source_ref_version: Mapped[int | None] = mapped_column(Integer)
    # ФНР-15: ревизия «ПСИ-редактора» — номер одобренной версии и состояние вердикта
    manager_review_version: Mapped[int | None] = mapped_column(Integer)
    manager_review_state: Mapped[str | None] = mapped_column(String(16))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (UniqueConstraint("task_id", "kind", name="uq_checklist_task_kind"),)


class ChecklistItem(Base):
    __tablename__ = "checklist_item"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    checklist_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("checklist.id", ondelete="CASCADE"))
    position: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(8), default="item")  # heading|item
    level: Mapped[int | None] = mapped_column(SmallInteger)  # 1..5 для заголовков
    text: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(
        String(12), default="todo"
    )  # todo|in_progress|closed|done|failed|not_done
    # причина «не выполнено» / «неактуален» (FNR-22 4.1.1, миграция 0037)
    reason: Mapped[str | None] = mapped_column(Text)
    psi_expected: Mapped[str | None] = mapped_column(Text)
    psi_actual: Mapped[str | None] = mapped_column(Text)
    # ссылки из других проектов на задачу не блокируют её удаление, а очищаются
    # (СТ FNR_17 §4.7.1.2 п.3, миграция 0026): bug_task_id — СТ §4.7.1.4,
    # linked_task_id — поведение базы с 0019 (ранее модель молчала — AC-4.7.1.3)
    bug_task_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("task.id", ondelete="SET NULL")
    )
    # ФНР-15: карта покрытия «пункт ПСИ ↔ задача» и признак механического переноса
    linked_task_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("task.id", ondelete="SET NULL")
    )
    carried_from_version: Mapped[int | None] = mapped_column(Integer)


class TaskRelation(Base):
    """Каноническое направление: do_after | blocked_by; на UI — зеркальный тип."""

    __tablename__ = "task_relation"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    from_task: Mapped[uuid.UUID] = mapped_column(ForeignKey("task.id", ondelete="CASCADE"))
    to_task: Mapped[uuid.UUID] = mapped_column(ForeignKey("task.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(12))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (UniqueConstraint("from_task", "to_task", "kind", name="uq_task_relation"),)


class Tag(Base):
    __tablename__ = "tag"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    label: Mapped[str] = mapped_column(String(64), unique=True)
    is_author: Mapped[bool] = mapped_column(Boolean, default=False)  # by_human / by_ai


class TaskTag(Base):
    __tablename__ = "task_tag"

    task_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("task.id", ondelete="CASCADE"), primary_key=True
    )
    tag_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tag.id"), primary_key=True)


class TaskAssignee(Base):
    """Единственный источник правды по исполнителям (ФТ-ah-10)."""

    __tablename__ = "task_assignee"

    task_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("task.id", ondelete="CASCADE"), primary_key=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("user.id"), primary_key=True)


class TaskComment(Base):
    __tablename__ = "task_comment"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    task_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("task.id", ondelete="CASCADE"))
    author_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("user.id"))
    body: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class TaskArtifact(Base):
    """Артефакт этапа; повторный цикл доработки = новая версия (ФТ-ah-38)."""

    __tablename__ = "task_artifact"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    task_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("task.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(16))  # dev_report|review_report|qa_report|handoff
    version: Mapped[int] = mapped_column(Integer, default=1)
    body_md: Mapped[str] = mapped_column(Text)
    created_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("user.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (UniqueConstraint("task_id", "kind", "version", name="uq_task_artifact"),)


class TaskBranch(Base):
    """Ветка задачи task/<task-code> и её worktree (ФТ-ah-37)."""

    __tablename__ = "task_branch"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    # каскад от задачи: ветка уходит вместе с ней (СТ FNR_17 §4.7.1, миграция 0026);
    # ветки и рабочие копии на диске не трогаются (§8.2)
    task_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("task.id", ondelete="CASCADE"), unique=True
    )
    branch_name: Mapped[str] = mapped_column(String(64))
    worktree_path: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    merged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # прослеживаемость коммитов дочерней задачи (ФТ-FNR14-03)
    head_commit: Mapped[str | None] = mapped_column(String(64))
    merge_commit: Mapped[str | None] = mapped_column(String(64))
    diff_stats: Mapped[dict | None] = mapped_column(JSONB)


class TaskStamp(Base):
    """Печать верификации дельты (концепт «печать», 13.12.2026): ревью/QA
    одобряют не задачу, а конкретную дельту ветки. Активная печать одного
    вида на задачу (частичный уникальный индекс); пока продуктовые файлы с
    момента зачёта (head_commit) не менялись, статусы ревью/теста проходят
    без агентов. Инфраструктурные касания (docs/.harness/*.md) печать
    сохраняют — AH-293: семь кругов ревью на APPROVED-код."""

    __tablename__ = "task_stamp"
    __table_args__ = (
        Index(
            "idx_task_stamp_active",
            "task_id",
            "kind",
            unique=True,
            postgresql_where=text("revoked_at IS NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    task_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("task.id", ondelete="CASCADE"))
    # 'review' | 'qa' — чей зачёт
    kind: Mapped[str] = mapped_column(String(16))
    # HEAD ветки задачи на момент одобрения: с ним сравнивается дельта
    head_commit: Mapped[str] = mapped_column(String(64))
    # версия отчёта, из которого зачёт (прослеживаемость)
    report_version: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class TaskRun(Base):
    """Прогон агента (решение 25.10.2026): heartbeat/исход — у прогона, не у задачи.
    Позволяет режиму «параллельно» вести несколько одновременных исполнений (AC-4.4.3.1)."""

    __tablename__ = "task_run"
    __table_args__ = (
        Index(
            "uq_task_run_active",
            "task_id",
            "agent_id",
            unique=True,
            postgresql_where=text("finished_at IS NULL"),
        ),
        Index("idx_task_run_task", "task_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    task_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("task.id", ondelete="CASCADE"))
    agent_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("user.id"))
    status_key: Mapped[str] = mapped_column(String(32))
    attempt_no: Mapped[int] = mapped_column(SmallInteger, default=1)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    heartbeat_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    outcome: Mapped[str | None] = mapped_column(String(16))  # success|failed|blocked|interrupted
    detail: Mapped[str | None] = mapped_column(Text)
    # машиночитаемый код исхода/отказа (timeout_work, turns_limit, soft_turns,
    # checklist_not_closed…): планировщик решает по коду, а не подстроками
    # в detail (анализ 03.11.2026 — миграция 0013)
    reason_code: Mapped[str | None] = mapped_column(String(32))
    # расход токенов прогоном, накопительно (решение владельца 27.10.2026):
    # раннер после каждого хода SDK пишет абсолютные значения — идемпотентно
    input_tokens: Mapped[int] = mapped_column(BigInteger, default=0, server_default=text("0"))
    output_tokens: Mapped[int] = mapped_column(BigInteger, default=0, server_default=text("0"))
    cache_tokens: Mapped[int] = mapped_column(BigInteger, default=0, server_default=text("0"))
    # заполненность окна последнего одиночного хода и фактическая модель прогона (FNR-21 FR-6/FR-7)
    last_context_tokens: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    model_used: Mapped[str | None] = mapped_column(String(128))
    connection_name: Mapped[str | None] = mapped_column(String(64))
    session_id: Mapped[str | None] = mapped_column(
        String(64)
    )  # SDK-сессия прогона — для resume (30.10.2026)
    # отметки остановки (СТ FNR_17 §4.1.1, миграция 0025): время запроса
    # на остановку (демон 4.3.1) и время фактической остановки прогона
    stop_requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    stopped_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # признак «проект удаляется» (СТ §4.3.1.2 п.2/8, миграция 0027): пишет
    # сценарий удаления (4.7.3), читает шаг остановки прогонов (4.3.1) —
    # такие прогоны останавливаются без срока ожидания
    project_deleting: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))


# Ссылки на UUID-диалект используются миграциями; держим импорт живым для mypy-полноты
_ = UUID


class TaskRunLog(Base):
    """Строка живого лога прогона агента (решение владельца 26.10.2026):
    промт, размышления, вызовы инструментов — для панели «вкладка Агент».
    Сырые строки чистятся retention-тиком по настраиваемому окну
    runlog.retention_days (дефолт 7 дней, решение 26.11.2026); итоги
    остаются в хронике."""

    __tablename__ = "task_run_log"
    __table_args__ = (Index("idx_task_run_log_run", "run_id", "seq"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("task_run.id", ondelete="CASCADE"))
    seq: Mapped[int] = mapped_column(Integer)  # порядок внутри прогона, с 1
    kind: Mapped[str] = mapped_column(String(16))  # prompt|system|thinking|tool|tool_result|report
    text: Mapped[str | None] = mapped_column(Text)
    data: Mapped[dict | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class TaskSearchToken(Base):
    """Слово тела отчёта/комментария для нечёткой ветки поиска (AH-383, AC-3).

    Пишется ТОЛЬКО триггерами (миграция 0035: fn_task_search_token_sync на
    task_artifact.body_md и task_comment.body) и бэкфиллом миграции — ORM-записей
    сюда нет; поиск читает их кандидатским подзапросом `q <% token` (GIN trgm по
    коротким словам — селективно, в отличие от `q <% body` по длинным телам)."""

    __tablename__ = "task_search_token"

    etype: Mapped[str] = mapped_column(String(16), primary_key=True)  # artifact | comment
    eid: Mapped[uuid.UUID] = mapped_column(primary_key=True)  # id строки-источника
    token: Mapped[str] = mapped_column(String(64), primary_key=True)
