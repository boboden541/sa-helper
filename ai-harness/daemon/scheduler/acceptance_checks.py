"""Проверки приёмки истории в прогонах её детей (СТ FNR-22 4.2.4 п.3–4).

Ребёнок истории получает в пачку проверки своих критериев из декларации
приёмки; исполняются они из версии ветки истории (выгрузка каталога), а не из
рабочей копии ребёнка. На приёмке — после каждого прогона демоном (без
переноса из прошлой пачки, область acceptance); инструментом harness_check —
на любом этапе, чтобы разработчик видел красное до сдачи. Задача приёмки сама
свои проверки не судит: её демон их не исполняет, harness_check — из её ветки
(рабочей копии автора — убедиться, что сценарии запускаются).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import sqlalchemy as sa

from daemon.acceptance import (
    ACC_ID_PREFIX,
    ACCEPTANCE_FILE,
    ACCEPTANCE_TAG,
    acceptance_dir,
    bind_dir,
    checks_for_child,
    coverage_gaps,
    export_dir,
    parse_story_acceptance,
    read_story_acceptance,
)
from daemon.checks import CheckConfigError, CheckOutcome, run_check, select_checks

CONFIG_CHECK = "acc-config"


COVERAGE_CHECK = "acc-coverage"


@dataclass(frozen=True)
class AcceptanceRunContext:
    project_root: str
    story_code: str
    branch: str  # откуда читать: ветка истории; у задачи приёмки — её собственная
    task_code: str
    description: str
    is_acceptance: bool
    story_description: str = ""


async def has_tag(session, task_id, label: str) -> bool:
    found = await session.execute(
        sa.text(
            "SELECT 1 FROM task_tag tt JOIN tag t ON t.id = tt.tag_id "
            "WHERE tt.task_id = :i AND lower(t.label) = :l LIMIT 1"
        ),
        {"i": str(task_id), "l": label.lower()},
    )
    return found.first() is not None


async def is_acceptance_task(session, task_id) -> bool:
    return await has_tag(session, task_id, ACCEPTANCE_TAG)


async def run_path_guard(session, task) -> dict:
    """Конфиг охраны путей прогона: вложения закрыты всем, каталог приёмки
    истории открыт только её задаче приёмки (daemon/runner/path_guard.py)."""
    from usecase.task.git_refs import branch_names

    from daemon.runner.path_guard import guard_config

    story = await session.get(type(task), task.story_id) if task.story_id else None
    acc = bool(story) and await is_acceptance_task(session, task.id)
    story_branch = (await branch_names(session, task)).story_branch if story else None
    return guard_config(task.code, story.code if story else None, acc, story_branch)


async def run_context(session, task) -> AcceptanceRunContext | None:
    """None — задача не ребёнок истории с веткой (проверок приёмки нет)."""
    if not task.story_id:
        return None
    from usecase.task.git_refs import task_git_refs

    refs = await task_git_refs(session, task)
    if refs is None or not refs.story_code or not refs.story_branch:
        return None
    acc = await is_acceptance_task(session, task.id)
    story = await session.get(type(task), task.story_id) if acc else None
    return AcceptanceRunContext(
        project_root=refs.root,
        story_code=refs.story_code,
        branch=refs.branch if acc else refs.story_branch,
        task_code=task.code,
        description=task.description_md or "",
        is_acceptance=acc,
        story_description=(story.description_md or "") if story else "",
    )


def coverage_outcome(ctx: AcceptanceRunContext, spec) -> CheckOutcome:
    """Задача приёмки: каждый критерий истории — проверка или «ручной (ПСИ)»."""
    gaps = coverage_gaps(ctx.story_description, spec)
    where = f"{acceptance_dir(ctx.story_code)}/{ACCEPTANCE_FILE}"
    return CheckOutcome(
        check=COVERAGE_CHECK,
        title="Приёмка: покрытие критериев истории",
        passed=not gaps,
        detail=(
            f"{where}: не покрыто {len(gaps)}\n" + "\n".join(gaps[:20])
            if gaps
            else f"{where}: все критерии истории связаны с проверкой или пометкой «ручной (ПСИ)»"
        ),
    )


async def story_acceptance_outcomes(
    maker,
    task,
    cwd: str | None,
    status_key: str,
    status_kind: str | None,
    has_gate: bool,
    cfg,
    force: bool = False,
) -> list[CheckOutcome]:
    """force — harness_check: проверки критериев ребёнка без отбора по этапу."""
    if not cwd:
        return []
    from repository.models import Task

    async with maker() as s:  # своя сессия: объект задачи вызывающего может быть отсоединён
        fresh = await s.get(Task, task.id)
        ctx = await run_context(s, fresh) if fresh is not None else None
    if ctx is None:
        return []
    own_dir = Path(cwd) / acceptance_dir(ctx.story_code)
    try:
        if ctx.is_acceptance:  # автор проверяет свои сценарии в рабочей копии
            decl = own_dir / ACCEPTANCE_FILE
            spec = (
                parse_story_acceptance(ctx.story_code, decl.read_text(encoding="utf-8"))
                if decl.is_file()
                else None
            )
        else:
            spec = await read_story_acceptance(ctx.project_root, ctx.story_code, ctx.branch)
    except (CheckConfigError, OSError) as err:
        return [
            CheckOutcome(
                check=CONFIG_CHECK,
                title="Проверки приёмки истории",
                passed=False,
                unknowns=[str(err)],
            )
        ]
    if ctx.is_acceptance and not force:
        return [coverage_outcome(ctx, spec)]  # свои сценарии автор демоном не судит
    if spec is None:
        return [coverage_outcome(ctx, spec)] if ctx.is_acceptance else []
    defs = (
        [d for d in spec.checks if d.scope != "story"]
        if ctx.is_acceptance
        else checks_for_child(spec, ctx.task_code, ctx.description)
    )
    timeout = int(cfg.get("daemon.check_timeout_seconds") or 600)
    if not force:
        profile = "fast" if status_kind == "work" else "full"
        defs = [
            d
            for d, _t in select_checks(
                defs, status_key, status_kind, timeout, has_gate, profile=profile
            )
        ]
    if not defs:
        return [coverage_outcome(ctx, spec)] if ctx.is_acceptance else []
    exec_dir = (
        own_dir
        if ctx.is_acceptance
        else await export_dir(ctx.project_root, ctx.story_code, ctx.branch, Path(cwd))
    )
    if exec_dir is None:
        return [
            CheckOutcome(
                check=CONFIG_CHECK,
                title="Проверки приёмки истории",
                passed=False,
                unknowns=[f"не удалось выгрузить {acceptance_dir(ctx.story_code)} из {ctx.branch}"],
            )
        ]
    outcomes = [coverage_outcome(ctx, spec)] if ctx.is_acceptance else []
    vctx = await _kind_context(maker, task, ctx.project_root)
    for d in bind_dir(defs, ctx.story_code, str(exec_dir)):
        limit = d.timeout_sec if d.timeout_sec != 600 else timeout  # 600 — «не задан»
        if d.kind == "design_review":
            continue  # дизайн-ревью исполняет демон после пачки по свежим сверкам
        if d.kind == "visual":
            from daemon.visual.runner import run_visual_check

            outcomes.append(await run_visual_check(d, Path(cwd), limit, vctx))
            continue
        refs = vctx.att_refs if vctx is not None else None
        outcomes.append(await run_check(d, Path(cwd), limit, att_refs=refs))
    return outcomes


async def _kind_context(maker, task, project_root):
    """Вложения и паспорт для проверок приёмки (визуальная сверка, {att:<имя>})."""
    from repository.models import Task

    from daemon.visual.runner import visual_context

    async with maker() as s:
        fresh = await s.get(Task, task.id)
        return await visual_context(s, fresh, project_root) if fresh is not None else None


async def add_story_acceptance(
    maker, task, cwd, status_key, status_kind, has_gate, cfg, outcomes, plan, reused
) -> tuple[list[CheckOutcome], bool]:
    """Пачка прогона + проверки приёмки. Полностью перенесённая пачка (reused)
    при наличии проверок приёмки становится полной: перенос + свежие acc-."""
    acc = await story_acceptance_outcomes(maker, task, cwd, status_key, status_kind, has_gate, cfg)
    if not acc:
        return outcomes, reused
    if reused and plan is not None:
        from daemon.scheduler.check_reuse import carried_outcomes

        async with maker() as s:
            outcomes = await carried_outcomes(s, task.id, plan.reuse)
    return list(outcomes) + acc, False


def is_acceptance_check(check_id: str) -> bool:
    return check_id.startswith(ACC_ID_PREFIX)
