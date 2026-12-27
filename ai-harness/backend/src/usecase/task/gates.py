"""Загрузка данных гейтов задачи: чеклисты, жёсткие связи, артефакты, ПСИ."""

from __future__ import annotations

import sqlalchemy as sa
from domain.transition.engine import ChecklistState, GateData
from repository.models import Checklist, ChecklistItem, Task, TaskArtifact, TaskType
from sqlalchemy.ext.asyncio import AsyncSession

from usecase.journal.checklist_rules import OPEN_STATUSES


async def load_gate_data(session: AsyncSession, task: Task) -> GateData:
    checklists: dict[str, ChecklistState] = {}
    rows = (
        await session.execute(
            sa.select(
                Checklist.kind, ChecklistItem.status, ChecklistItem.text, ChecklistItem.reason
            )
            .join(ChecklistItem, ChecklistItem.checklist_id == Checklist.id)
            .where(Checklist.task_id == task.id, ChecklistItem.kind == "item")
            .order_by(ChecklistItem.position)
        )
    ).all()
    for kind, status, text, reason in rows:
        st = checklists.setdefault(kind, ChecklistState(exists=True))
        # открытые — todo/in_progress/not_done (FNR-22 4.1.1); failed — отдельно
        not_done = st.not_done
        if status == "not_done":
            not_done = (*not_done, f"«{(text or '')[:60]}» — {reason or 'причина не указана'}")
        checklists[kind] = ChecklistState(
            exists=True,
            total=st.total + 1,
            open=st.open + (1 if status in OPEN_STATUSES else 0),
            failed=st.failed + (1 if status == "failed" else 0),
            not_done=not_done,
        )
    # созданный, но пустой чеклист — «существует»
    kinds = (
        await session.execute(sa.select(Checklist.kind).where(Checklist.task_id == task.id))
    ).scalars()
    for kind in kinds:
        checklists.setdefault(kind, ChecklistState(exists=True))

    # жёсткие связи: каноническая запись (this blocked_by other); у детей одной
    # истории связь снимает вливание предшественника (FNR-22 4.2.3)
    from usecase.task.blockers import open_blockers

    blockers = await open_blockers(session, task)

    # артефакты этапов: какие kind уже записаны (гейт cond_artifact, engine.py)
    artifact_kinds = (
        await session.execute(sa.select(TaskArtifact.kind).where(TaskArtifact.task_id == task.id))
    ).scalars()

    # непройденные пункты ПСИ истории (гейт входа в done)
    psi_failed = (
        await session.execute(
            sa.select(sa.func.count())
            .select_from(ChecklistItem)
            .join(Checklist, Checklist.id == ChecklistItem.checklist_id)
            .where(
                Checklist.task_id == task.id,
                Checklist.kind == "psi",
                ChecklistItem.status == "failed",
            )
        )
    ).scalar_one()

    # свежесть плана (версионирование эталона, 03.11.2026): у истории —
    # psi-план (заверяется регистрацией версии документа), у остальных —
    # чеклист разработчика (заверяется обновлением). Плана нет у истории —
    # тоже дрейф (0 < ref_version)
    tkey = (
        await session.execute(sa.select(TaskType.key).where(TaskType.id == task.task_type_id))
    ).scalar_one()
    plan_stale: tuple[int, int] | None = None
    if tkey == "story":
        stamp = (
            await session.execute(
                sa.select(Checklist.source_ref_version).where(
                    Checklist.task_id == task.id, Checklist.kind == "psi"
                )
            )
        ).scalar_one_or_none()
        if stamp is None or stamp < task.ref_version:
            plan_stale = (task.ref_version, stamp or 0)
    else:
        dev = (
            await session.execute(
                sa.select(Checklist.source_ref_version).where(
                    Checklist.task_id == task.id, Checklist.kind == "developer"
                )
            )
        ).scalar_one_or_none()
        if dev is not None and dev < task.ref_version:
            plan_stale = (task.ref_version, dev)

    failed_checks, mismatched, open_unknowns, unknown_samples = await load_oracle_gate_data(
        session, task
    )
    protected_deletions: tuple[str, ...] = ()
    if tkey == "story" and task.status_key not in ("done", "canceled"):
        from usecase.task.protected_gate import story_protected_deletions

        protected_deletions = await story_protected_deletions(session, task)

    # FNR-21 FR-3.3: политика строгости гейта claims (strict | auto | warn | off).
    # По умолчанию strict (совместимость); auto = strict только для analyse_task.
    claims_policy_raw = (
        await session.execute(
            sa.text("SELECT value FROM app_setting WHERE key = 'daemon.claims_policy'")
        )
    ).scalar_one_or_none()
    cpol = (claims_policy_raw or "strict").strip().lower()
    if cpol in ("warn", "off"):
        claims_enforced = False
    elif cpol == "auto":
        claims_enforced = tkey == "analyse_task"
    else:
        claims_enforced = True

    return GateData(
        checklists=checklists,
        open_blockers=tuple((b.code, b.title, b.reason) for b in blockers),
        artifacts={k: True for k in artifact_kinds},
        psi_failed=psi_failed,
        plan_stale=plan_stale,
        failed_checks=failed_checks,
        mismatched_claims=mismatched,
        claims_enforced=claims_enforced,
        open_unknowns=open_unknowns,
        unknown_samples=unknown_samples,
        protected_deletions=protected_deletions,
    )


def _own_batch():
    """Пачки предварительного слияния (FNR-22 4.2.5) — проверка вливания
    ребёнка, а не состояния самой истории: гейты истории их не читают."""
    from repository.models import TaskCheck

    from usecase.story.story_pack import PREMERGE_PREFIX

    return sa.or_(
        TaskCheck.batch_label.is_(None), ~TaskCheck.batch_label.startswith(PREMERGE_PREFIX)
    )


async def load_oracle_gate_data(
    session: AsyncSession, task: Task
) -> tuple[tuple, int, int, tuple[str, ...]]:
    """Данные внешних оракулов (миграция 0021): последняя пачка программных
    проверок (строки одной batch_id — новые перекрывают старые), утверждения
    последнего отчёта с битыми ссылками, открытые неизвестности high/critical
    с образцами «id: текст». Пусто — гейты не мешают (проект без checks.json
    и отчёты без claims)."""
    from repository.models import TaskCheck, TaskClaim, Unknown

    latest_batch = (
        await session.execute(
            sa.select(TaskCheck.batch_id)
            .where(TaskCheck.task_id == task.id, _own_batch())
            .order_by(TaskCheck.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    failed: list[tuple[str, str]] = []
    if latest_batch is not None:
        rows = (
            await session.execute(
                sa.select(TaskCheck.check, TaskCheck.title, TaskCheck.passed, TaskCheck.unknowns)
                .where(TaskCheck.task_id == task.id, TaskCheck.batch_id == latest_batch)
                .order_by(TaskCheck.created_at)
            )
        ).all()
        for check, title, passed, unknowns in rows:
            # неизвестное никогда не засчитывается как успех
            if not passed or (unknowns or []):
                failed.append((check, title or check))

    latest_claim_run = (
        await session.execute(
            sa.select(TaskClaim.run_id)
            .where(TaskClaim.task_id == task.id)
            .order_by(TaskClaim.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    # гейт читает утверждения ПОСЛЕДНЕГО отчёта, где они были (новый отчёт без
    # claims старые не отменяет — их мог закрыть только новый отчёт с claims)
    mismatched = (
        await session.execute(
            sa.select(sa.func.count())
            .select_from(TaskClaim)
            .where(
                TaskClaim.task_id == task.id,
                TaskClaim.run_id.is_not_distinct_from(latest_claim_run),
                TaskClaim.status == "mismatch",
            )
        )
    ).scalar_one()

    open_unknowns = (
        await session.execute(
            sa.select(sa.func.count())
            .select_from(Unknown)
            .where(
                Unknown.task_id == task.id,
                Unknown.status != "resolved",
                Unknown.severity.in_(("high", "critical")),
            )
        )
    ).scalar_one()
    unknown_rows = (
        await session.execute(
            sa.select(Unknown.question, Unknown.question_hash)
            .where(
                Unknown.task_id == task.id,
                Unknown.status != "resolved",
                Unknown.severity.in_(("high", "critical")),
            )
            .order_by(Unknown.severity, Unknown.created_at)
            .limit(5)
        )
    ).all()
    from domain.verification.citations import unknown_id

    samples = tuple(f"{unknown_id(h)}: {q[:150]}" for q, h in unknown_rows)
    return tuple(failed), int(mismatched or 0), int(open_unknowns or 0), samples


async def latest_batch_verdict(
    session: AsyncSession, task_id
) -> tuple[str | None, tuple[str, ...]]:
    """Вердикт последней пачки программных проверок (любой origin — гейт и
    пере-использование читают одну и ту же): «green» — все строки пройдены
    без неизвестностей; «red» — есть провал или неизвестность; None — пачек
    нет (проект без декларации — гейты и быстрый путь не мешают).
    Второе значение — идентификаторы проверок пачки (сравнение состава при
    пере-использовании, СТ FNR-19 4.2.1)."""
    from repository.models import TaskCheck

    latest = (
        await session.execute(
            sa.select(TaskCheck.batch_id)
            .where(TaskCheck.task_id == task_id, _own_batch())
            .order_by(TaskCheck.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if latest is None:
        return None, ()
    rows = (
        await session.execute(
            sa.select(TaskCheck.check, TaskCheck.passed, TaskCheck.unknowns)
            .where(TaskCheck.task_id == task_id, TaskCheck.batch_id == latest)
            .order_by(TaskCheck.created_at)
        )
    ).all()
    ids = tuple(check for check, _passed, _unknowns in rows)
    green = all(passed and not (unknowns or []) for _check, passed, unknowns in rows)
    return ("green" if green else "red"), ids


async def latest_explicit_failures(session: AsyncSession, task_id) -> list[str]:
    """Заголовки ЯВНЫХ провалов последней пачки (код выхода ≠ 0, без
    неизвестностей) — причина блокировки стоп-крана (СТ FNR-19 4.1.3: пачка
    из одних неизвестностей провалом не считается)."""
    from repository.models import TaskCheck

    latest = (
        await session.execute(
            sa.select(TaskCheck.batch_id)
            .where(TaskCheck.task_id == task_id, _own_batch())
            .order_by(TaskCheck.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if latest is None:
        return []
    rows = (
        await session.execute(
            sa.select(TaskCheck.title, TaskCheck.passed, TaskCheck.unknowns)
            .where(TaskCheck.task_id == task_id, TaskCheck.batch_id == latest)
            .order_by(TaskCheck.created_at)
        )
    ).all()
    return [
        title or "проверка"
        for title, passed, unknowns in rows
        if not passed and not (unknowns or [])
    ]
