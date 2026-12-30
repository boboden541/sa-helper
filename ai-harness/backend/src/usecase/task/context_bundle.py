"""Контекстный бандл агента: постановка + чеклисты + отчёты этапов + комментарии +
связи + хвост хроник (СТ §4.3.1; чеклист — источник истины о прогрессе, 02.11.2026).
"""

from __future__ import annotations

import re

import sqlalchemy as sa
from repository.models import (
    Checklist,
    ChecklistItem,
    Chronicle,
    Project,
    PsiDocument,
    Tag,
    Task,
    TaskArtifact,
    TaskComment,
    TaskRelation,
    TaskTag,
    TaskType,
    User,
)
from sqlalchemy.ext.asyncio import AsyncSession

# статусы ПУНКТОВ чеклиста (done/closed) — не путать со статусами задач
# (terminal = done/canceled); другой словарь, канон CHILD_* на них не указывает
_OPEN = ("done", "closed")


SPEC_HARD_CAP = 40_000


def _squeeze(text: str, limit: int = 4000) -> str:
    """Длинный артефакт → начало + конец (вердикты обычно в конце отчёта)."""
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    head, tail = text[:1200], text[-(limit - 1200) :]
    return f"{head}\n…[сокращено]…\n{tail}"


async def dossier_line(session: AsyncSession, task: Task) -> str:
    """Строка контекста про досье. В worktree-режиме (у задачи есть ветка и
    одноразовый worktree) путь делает АБСОЛЮТНЫМ в главный checkout: досье —
    gitignored-документы, относительно cwd агента они ушли бы в worktree и
    удалялись его уборкой безвозвратно; абсолют — все агенты всех worktree
    читают и пишут документы в одном месте, у человека они не «пропадают»."""
    from infrastructure.paths import host_to_container, task_repo_root
    from repository.models import Project, TaskBranch

    project = await session.get(Project, task.project_id)
    base = None
    if project is not None and project.path:
        tb_row = (
            await session.execute(sa.select(TaskBranch).where(TaskBranch.task_id == task.id))
        ).scalar_one_or_none()
        if tb_row is not None:
            base = host_to_container(task_repo_root(project.path, task.repo_path)).rstrip("/")
    if base:
        return (
            "Досье задачи — АБСОЛЮТНЫЙ путь в главном checkout проекта "
            "(не внутри твоего рабочего каталога!): "
            f"{base}/{task.dossier_path} — вход своего этапа и результаты предыдущих "
            "этапов бери в нём, свои документы пиши туда же по этому абсолютному пути"
        )
    return (
        "Досье задачи (каталог документов этапов, путь относительно корня проекта): "
        f"{task.dossier_path} — вход своего этапа и результаты предыдущих этапов бери "
        "в нём, свои документы пиши туда же"
    )


async def branch_line(session: AsyncSession, task: Task, type_key: str) -> str | None:
    """Строка про ветки (политика 24.12.2026): куда вливается работа задачи.
    Только для задач, у которых ветка уже заведена (строка task_branch)."""
    from usecase.task.git_refs import branch_names, stored_branch

    if type_key not in ("story", "common_task", "bug"):
        return None
    if await stored_branch(session, task.id) is None:
        return None
    names = await branch_names(session, task)
    if type_key == "story":
        return (
            f"Ветка истории: `{names.branch}` — в неё демон вливает задачи истории; "
            "в базовую ветку её вливает человек через PR"
        )
    if names.story_branch:
        return (
            f"Ветка задачи: `{names.branch}`, родитель — ветка истории `{names.story_branch}`: "
            "догон перед прогоном и слияние перед «Готово» идут в ветку истории, не в main"
        )
    return (
        f"Ветка задачи: `{names.branch}` от базовой ветки проекта; в базовую её вливает "
        "человек через PR — сам не вливай и не пушь"
    )


async def build_context_md(session: AsyncSession, task: Task, light: bool = False) -> str:
    # FNR-21 FR-6.3: light=True — «лёгкий старт» после миграции контекста
    # (жёсткий бюджет ≤ 15K токенов на первый ход): постановка сжимается,
    # тяжёлые секции (Story Delta, отчёты этапов, комментарии, соседи, хроника)
    # пропускаются — всё важное уже в капсуле передачи и открытых пунктах
    # чеклиста, которые остаются в контексте всегда.
    # ФТ-FNR15-08.3: изоляция контекста «ПСИ-редактора» — на psi_review агент видит
    # ТОЛЬКО документ и адреса/учётки стенда. Никаких исходников, Story Delta,
    # чеклистов и хроник: ревизия «глазами менеджера» падает, если у неё есть
    # возможность «додумать» по коду.
    # ФТ-FNR15-08.3 + ФНР-16: изолированный контекст — поведение статуса
    # (naive_review), не литеральный ключ
    from domain.flow.behaviors import NAIVE_REVIEW, has_behavior

    if await has_behavior(session, task, NAIVE_REVIEW):
        return await _psi_review_bundle(session, task)

    type_key = (
        await session.execute(sa.select(TaskType.key).where(TaskType.id == task.task_type_id))
    ).scalar_one()
    tags = (
        (
            await session.execute(
                sa.select(Tag.label)
                .join(TaskTag, TaskTag.tag_id == Tag.id)
                .where(TaskTag.task_id == task.id)
            )
        )
        .scalars()
        .all()
    )

    parts = [
        f"Задача {task.code} [{type_key}] — {task.title}",
        f"Статус: {task.status_key}; приоритет: {task.priority}; теги: {', '.join(tags)}",
        *(
            [f"Репозиторий доработки: {task.repo_path} (рабочая копия и ветка задачи — в нём)"]
            if task.repo_path
            else []
        ),
        *([line] if (line := await branch_line(session, task, type_key)) else []),
        *([await dossier_line(session, task)] if task.dossier_path else []),
        # постановка — целиком (решение владельца 25.12.2026): прежний лимит
        # 6000/4000 вырезал середину — у AH-389 11 из 12 промтов теряли пункты
        # «Что сделать». Размер держит проверка постановки при create_tasks;
        # здесь — только предохранитель от патологии
        "\n## Постановка\n" + _squeeze(task.description_md or "(описание пусто)", SPEC_HARD_CAP),
    ]
    if light:
        parts.insert(
            1,
            "РЕЖИМ ЛЁГКОГО СТАРТА (миграция контекста, FNR-21): это продолжение "
            "этапа на свежей сессии. Работай строго от капсулы передачи (секция "
            "Handoff ниже) и открытых пунктов чеклиста — код, ветка и коммиты "
            "уже в worktree; репозиторий заново не сканируй.",
        )
    # FNR-22 4.2.2: правила истории дословно — сразу после постановки ребёнка;
    # 4.6.2/4.6.4/4.6.5: охват файлов, правки вне охвата, зона чужой истории
    from usecase.task.scope_bundle import scope_block
    from usecase.task.story_rules_block import story_rules_block

    parts += [b for b in (await story_rules_block(session, task),) if b]
    parts += [b for b in (await scope_block(session, task, type_key),) if b]
    # СТ FNR-22 4.1.2: остановленное вливание — и в лёгком старте (это поручение)
    from usecase.task.merge_guard_note import stopped_merge_block

    if stopped := await stopped_merge_block(session, task):
        parts.append(stopped)
    from usecase.attachment.context import attachments_block  # FNR-22 4.3.1 п.7

    if att_block := await attachments_block(session, task):
        parts.append(att_block)

    # здоровье psi-плана: сравнение версий эталона и заверки плана —
    # вычисляемый факт, агент обязан увидеть дрейф (решение владельца 03.11.2026)
    if type_key == "story":
        from usecase.story.reference import psi_plan_ref_version

        plan_ref = await psi_plan_ref_version(session, task.id)
        if plan_ref is None:
            parts.append(
                "\n⚠ PSI-ПЛАНА НЕТ: документ ПСИ не зарегистрирован. "
                "Составь документ и зарегистрируй версию инструментом "
                "mcp__harness__register_psi (payload_file из .harness/plans/<код>/) — "
                "чеклист psi станет планом прогона. Методология psi-methodology."
            )
        elif plan_ref < task.ref_version:
            parts.append(
                f"\n⚠ ПЛАН ПСИ УСТАРЕЛ: эталон постановки v{task.ref_version}, "
                f"план заверен v{plan_ref}. Сначала пересмотри план под текущий "
                "эталон (сверь с psi.md, дополни/убери пункты) и зарегистрируй "
                "новую версию документа — потом прогон. "
                "Методология psi-methodology: «Полный прогон обязателен»."
            )
        else:
            parts.append(
                f"\nПлан ПСИ актуален: эталон v{task.ref_version}, план заверен v{plan_ref}."
            )
        from usecase.story.psi import unresolved_psi_rejection

        rejected = await unresolved_psi_rejection(session, task)
        if rejected is not None:
            rej_version, rej_note = rejected
            parts.append(
                f"\n⚠ ПСИ v{rej_version} ОТКЛОНЁН ПСИ-редактором — этап НЕ завершён. "
                f"Исправь документ по причинам ниже и зарегистрируй v{rej_version + 1} "
                "инструментом mcp__harness__register_psi; без новой версии отчёт "
                "success не принимается. Редактор видит документ целиком (вводная "
                "часть + пункты): подготовку, на которую ссылаются пункты, держи в "
                "документе, а не в досье.\nПричины отказа:\n" + rej_note[:6000]
            )

        # ФТ-FNR15-02: дельта-брифинг — какие пункты плана затронуты с момента
        # последней регистрации версии документа. База = created_at последнего
        # psi_document; затронуты дети с updated_at позже базы (или без базы — все).
        status_meta = None
        try:
            from domain.flow.behaviors import status_def

            status_meta = await status_def(session, task)
        except Exception:  # noqa: BLE001 — нет статуса в графе: блок дельты не строится
            status_meta = None
        if status_meta is not None and status_meta.kind == "review" and not light:
            last_doc = (
                await session.execute(
                    sa.select(PsiDocument.version, PsiDocument.created_at)
                    .where(PsiDocument.story_id == task.id)
                    .order_by(PsiDocument.version.desc())
                    .limit(1)
                )
            ).first()
            base_v = last_doc[0] if last_doc else None
            base_dt = last_doc[1] if last_doc else None

            ch_q = sa.select(Task.id, Task.code, Task.title, Task.status_key).where(
                Task.story_id == task.id
            )
            if base_dt is not None:
                ch_q = ch_q.where(Task.updated_at > base_dt)
            affected = (await session.execute(ch_q.order_by(Task.code))).all()

            if affected:
                doc_rows = (
                    await session.execute(
                        sa.select(ChecklistItem.id, ChecklistItem.linked_task_id)
                        .join(Checklist, Checklist.id == ChecklistItem.checklist_id)
                        .where(
                            Checklist.task_id == task.id,
                            Checklist.kind == "psi",
                            ChecklistItem.kind == "item",
                        )
                        .order_by(ChecklistItem.position)
                    )
                ).all()
                # П.N — документная нумерация: сквозной счёт по ВСЕМ пунктам
                # документа (как psi.md и /psi/items); раньше счёт шёл только
                # по пунктам со связью — агент получал «затронуты П.2» по
                # чужому номеру при наличии несвязанных пунктов (11.11.2026)
                cover: dict = {}
                for n, (_iid, lid) in enumerate(doc_rows, 1):
                    if lid is not None:
                        cover.setdefault(lid, []).append(f"П.{n}")
                base_label = f"v{base_v}" if base_v else "документа нет"
                lines = [
                    f"\n## Дельта ПСИ (база: {base_label}) — пункты на переработку:",
                    "Переработай/создай ТОЛЬКО эти пункты (с taskCode) — остальные"
                    " переносятся системой (carry-forward). Методология psi-methodology.",
                ]
                for tid, tcode, ttitle, tstatus in affected:
                    pts = cover.get(tid)
                    if pts:
                        lines.append(
                            f"- {tcode} «{ttitle}» [{tstatus}] — "
                            f"затронуты пункты {', '.join(pts)} — ПЕРЕРАБОТАТЬ"
                        )
                    else:
                        lines.append(
                            f"- {tcode} «{ttitle}» [{tstatus}] — "
                            "НЕ покрыт ни одним пунктом — СОЗДАТЬ пункт"
                        )
                parts.append("\n".join(lines))

        # Срез изменений истории (Story Delta, ФТ-FNR14-03): дочерние задачи и баги
        from repository.models import TaskBranch

        children_q = (
            sa.select(
                Task.id,
                Task.code,
                Task.title,
                Task.status_key,
                TaskType.key.label("type_key"),
                TaskBranch.branch_name,
                TaskBranch.head_commit,
                TaskBranch.diff_stats,
            )
            .join(TaskType, TaskType.id == Task.task_type_id)
            .outerjoin(TaskBranch, TaskBranch.task_id == Task.id)
            .where(Task.story_id == task.id)
            .order_by(Task.code)
        )
        children_res = (await session.execute(children_q)).all()
        if children_res and not light:
            delta_lines = [
                f"\n## Срез изменений истории (Story Delta) — дочерних задач: {len(children_res)}"
            ]
            # последние dev-отчёты всех детей одним запросом (было N+1: отдельный
            # SELECT на каждого ребёнка при каждом построении контекста)
            child_ids = [r[0] for r in children_res]
            last_reports: dict = {}
            reps = (
                await session.execute(
                    sa.select(TaskArtifact.task_id, TaskArtifact.version, TaskArtifact.body_md)
                    .where(
                        TaskArtifact.task_id.in_(child_ids),
                        TaskArtifact.kind == "dev_report",
                    )
                    .order_by(TaskArtifact.version)
                )
            ).all()
            for rid, _ver, body in reps:
                last_reports[rid] = body
            for cid, ccode, ctitle, cstatus, ctype, cbranch, chead, cdiff in children_res:
                dev_rep = last_reports.get(cid)
                summary_short = ""
                if dev_rep:
                    summary_short = dev_rep.strip().split("\n\n")[0][:300]
                diff_txt = ""
                if isinstance(cdiff, dict) and cdiff.get("stat"):
                    stat_lines = cdiff["stat"].strip().split("\n")
                    diff_txt = f"\n  - Дифф: {', '.join(line.strip() for line in stat_lines[:4])}"

                delta_lines.append(
                    f"- **[{ctype}] {ccode} «{ctitle}»** — статус: {cstatus}"
                    + (f"; коммит: `{chead[:8]}` (ветка `{cbranch}`)" if chead else "")
                    + diff_txt
                    + (f"\n  - Резюме разработчика: {summary_short}" if summary_short else "")
                )
            parts.append("\n".join(delta_lines))

    # Инфраструктура тестового стенда (ФТ-FNR14-01)
    project = await session.get(Project, task.project_id)
    if project and project.path:
        import json
        from pathlib import Path

        from infrastructure.paths import host_to_container, task_repo_root

        root_path = Path(host_to_container(task_repo_root(project.path, task.repo_path)))
        stand_file = root_path / ".harness" / "stand.json"
        if stand_file.exists():
            try:
                stand_data = json.loads(stand_file.read_text(encoding="utf-8"))
                services = stand_data.get("services", {})
                auth = stand_data.get("auth", {})
                bootstrap = stand_data.get("bootstrap", {})

                stand_lines = ["\n## Параметры тестового стенда (.harness/stand.json)"]
                for s_name, s_info in services.items():
                    port = s_info.get("host_port")
                    url = s_info.get("base_url") or s_info.get("dsn") or f":{port}"
                    stype = s_info.get("type", "service")
                    stand_lines.append(f"- **{s_name}** [{stype}]: `{url}` (порт {port})")
                    try:
                        port_num = int(port)
                    except (TypeError, ValueError):
                        continue  # нечисловой порт не проверяем
                    if not 21000 <= port_num <= 29999:
                        stand_lines.append(
                            f"  - ⚠️ ПОРТ ВНЕ ПОЛИТИКИ 21000–29999: {port} — конфликт с "
                            "харнесом (:8000/:8088/:5433) или чужие порты контура; "
                            "перенесите сервис (методологии, глобальные docker-правила)."
                        )
                    if port_num in (8000, 8088, 5433):
                        stand_lines.append(
                            "  - ⚠️ ЗАПРЕЩЁННЫЙ ПОРТ: конфликт с харнесом "
                            "(:8000/:8088/:5433) — перенесите сервис."
                        )

                users = auth.get("test_users", [])
                if users:
                    stand_lines.append("### Тестовые пользователи")
                    for u in users[:3]:
                        stand_lines.append(
                            f"- {u.get('role', 'user')}: `{u.get('email')}` / `{u.get('password')}`"
                        )

                if bootstrap.get("healthcheck_cmd"):
                    stand_lines.append(f"- **Healthcheck:** `{bootstrap.get('healthcheck_cmd')}`")

                parts.append("\n".join(stand_lines))
            except Exception as err:  # noqa: BLE001 — невалидный манифест не роняет контекст
                # молчаливый пропуск дефектен (анализ 06.11): агент не узнавал,
                # что манифест нечитаем. Показываем отказ прямо в блоке
                parts.append(
                    f"\n## Параметры тестового стенда — МАНИФЕСТ НЕЧИТАЕМ: {str(err)[:200]}. "
                    "Проверь .harness/stand.json (валидный JSON?) и сообщи человеку."
                )

    # Чеклисты — ИСТОЧНИК ИСТИНЫ о прогрессе: открытые пункты = точка продолжения
    checks = (
        await session.execute(
            sa.select(
                Checklist.kind,
                ChecklistItem.position,
                ChecklistItem.kind.label("item_kind"),
                ChecklistItem.text,
                ChecklistItem.status,
            )
            .join(ChecklistItem, ChecklistItem.checklist_id == Checklist.id)
            .where(Checklist.task_id == task.id)
            .order_by(Checklist.kind, ChecklistItem.position)
        )
    ).all()
    if checks:
        by_kind: dict[str, list] = {}
        for kind, position, item_kind, text, status in checks:
            builder = by_kind.setdefault(kind, [])
            builder.append((position, item_kind, text, status))
        blocks = []
        for kind, rows in by_kind.items():
            # psi — документная нумерация П.N (как в psi.md, /psi/items|runs):
            # заголовки секций не нумеруются; раньше после первой секции
            # чеклист-позиция ≠ номер документа (анализ 09.11.2026)
            shown: list = []
            if kind == "psi":
                # счёт ТОЛЬКО по пунктам — enumerate до фильтра нумеровал бы
                # и заголовки (после первой секции снова расход с psi.md)
                n = 0
                for _p, ik, t, s in rows:
                    if ik == "item":
                        n += 1
                        shown.append((n, t, s))
            else:
                shown = [(p, t, s) for p, _ik, t, s in rows]
            open_items = [(n, t, s) for n, t, s in shown if s not in _OPEN]
            closed = [str(n) for n, t, s in shown if s in _OPEN]
            tag = "П." if kind == "psi" else "№"
            lines = [f"### Чеклист {kind} — закрыто {len(shown) - len(open_items)}/{len(shown)}"]
            lines += [f"- ☐ {tag}{n} {t} [{s}]" for n, t, s in open_items]
            if kind == "psi" and type_key == "story":
                lines.append(
                    "- Отмечай каждый пункт СРАЗУ после проверки: POST /stories/{код}/psi/items "
                    '{"position": N, "passed": true/false, "actual": "факт"} '
                    "через host.docker.internal:8000 — отметка переживает обрыв сессии"
                )
            if closed:
                lines.append(f"- ✓ закрыты: {tag}{f', {tag}'.join(closed)}")
            blocks.append("\n".join(lines))
        parts.append(
            "\n## Чеклисты — источник истины: открытые пункты = с чего продолжить\n"
            + "\n".join(blocks)
        )

    # Отчёты этапов: последние версии — итоги прошлых прогонов (вердикты, найденное).
    # Фильтр по задаче обязан стоять и во внешнем SELECT: джойн только по
    # (kind, version) притягивал последние отчёты ЧУЖИХ задач с той же парой —
    # контекст прогона раздувался до сотен тысяч знаков чужими проектами.
    # handoff — НЕ отсюда: документ передачи идёт в контекст отдельной секцией
    # «Handoff — документ предыдущего агента» по правилам СТ §4.3.4 (решает
    # причина закрытия ПОСЛЕДНЕГО прогона — run.py; здесь он усекался _squeeze
    # до 4000 и попадал даже когда секции не должно быть — AC-4.3.4.4/4.3.4.6)
    last_v = (
        sa.select(TaskArtifact.kind, sa.func.max(TaskArtifact.version).label("v"))
        .where(TaskArtifact.task_id == task.id, TaskArtifact.kind != "handoff")
        .group_by(TaskArtifact.kind)
        .subquery()
    )
    arts = (
        await session.execute(
            sa.select(TaskArtifact.kind, TaskArtifact.version, TaskArtifact.body_md)
            .where(TaskArtifact.task_id == task.id)
            .join(
                last_v, (TaskArtifact.kind == last_v.c.kind) & (TaskArtifact.version == last_v.c.v)
            )
            .order_by(TaskArtifact.kind)
        )
    ).all()
    if arts and not light:
        blocks = [
            f"### Отчёт {kind} (v{version})\n{_squeeze(body)}" for kind, version, body in arts
        ]
        parts.append(
            "\n## Отчёты этапов (итоги прошлых прогонов — не повторяй подтверждённое)\n"
            + "\n\n".join(blocks)
        )

    # Комментарии: последние 8 — прямой канал человека и прошлых агентов
    comments = (
        await session.execute(
            sa.select(TaskComment.body, User.name, User.user_type, TaskComment.id)
            .join(User, User.id == TaskComment.author_id)
            .where(TaskComment.task_id == task.id)
            .order_by(TaskComment.created_at.desc())
            .limit(8)
        )
    ).all()
    if comments and not light:
        # [comment:<id8>] у человеческих — источник «решения владельца» (FNR-22 4.1.4)
        lines = [
            f"- «{body[:2000]}» — {name} "
            + (f"(человек) [comment:{str(cid)[:8]}]" if ut == "human" else "(агент)")
            for body, name, ut, cid in reversed(comments)
        ]
        parts.append(
            "\n## Комментарии (последние; человеческие — приоритетны)\n" + "\n".join(lines)
        )

    relations = (
        await session.execute(
            sa.select(TaskRelation.kind, Task.code, Task.title)
            .join(Task, Task.id == TaskRelation.to_task)
            .where(TaskRelation.from_task == task.id)
        )
    ).all()
    if relations:
        lines = [f"- {kind} {code} «{title}»" for kind, code, title in relations]
        parts.append("\n## Связи\n" + "\n".join(lines))
    from usecase.task.research_context import awaited_results_md, research_directive_md

    for extra in (
        await awaited_results_md(session, task),
        await research_directive_md(session, task),
    ):
        if extra:
            parts.append(extra)

    # индекс задач проекта: коды соседей для declarations связей (relations_updates)
    siblings = (
        await session.execute(
            sa.select(Task.code, Task.title, Task.status_key)
            .join(Project, Project.id == Task.project_id)
            .where(
                Task.project_id == task.project_id,
                Task.status_key.notin_(("done", "canceled")),
                Task.id != task.id,
            )
            .order_by(Task.code)
            .limit(12)
        )
    ).all()
    if siblings and not light:
        # .all(): Result всегда truthy — секция печаталась с пустым телом
        lines = [f"- {code} «{title}» — {status}" for code, title, status in siblings]
        parts.append(
            "\n## Задачи проекта (для связей: что сначала, что потом, кто кого блокирует)\n"
            + "\n".join(lines)
        )

    # внешние оракулы (0021): проверки, битые ссылки, неизвестности, ответы человека
    from usecase.task.verification_bundle import verification_block

    oracles = await verification_block(session, task)
    if oracles:
        parts.append(oracles)

    # Допустимые переходы из текущего статуса: агент предлагает только их,
    # не догадывается о ключах статусов (инцидент AH-130: агент выдумал
    # «testing» вместо qa_ready — движок честно отказал, попытка сгорела)
    from repository.flow_queries import current_flow_version_id
    from repository.models import FlowStatus, FlowTransition, FlowVersion

    # fv_id заранее: подзапрос в ON джойна путал SQLAlchemy разрешение FROM
    # (анализ 03.11.2026); двухшаговое получение id — детерминированный план
    fv_id = await current_flow_version_id(session, task.task_type_id)
    edges = (
        await session.execute(
            sa.select(
                FlowTransition.to_status,
                FlowTransition.runner,
                FlowTransition.display,
                FlowStatus.label,
            )
            .join(FlowVersion, FlowVersion.id == FlowTransition.flow_version_id)
            .join(
                FlowStatus,
                (FlowStatus.flow_version_id == FlowTransition.flow_version_id)
                & (FlowStatus.status_key == FlowTransition.to_status),
            )
            .where(FlowVersion.id == fv_id, FlowTransition.from_status == task.status_key)
        )
    ).all()
    if edges:
        lines = [
            f"- → {to} «{label}» — исполнитель: {runner}" + (f" ({display})" if display else "")
            for to, runner, display, label in edges
        ]
        parts.append(
            "\n## Куда можно предлагать переход (только эти ключи статусов)\n" + "\n".join(lines)
        )

    # Открытые вопросы человеку (решение владельца 22.12 «не звать и не ждать»):
    # вопрос живёт на карточке, ответ человека доезжает до СЛЕДУЮЩЕЙ сессии
    # через эту секцию — ждать ответа в прогоне не нужно
    from repository.models import TaskQuestion

    open_qs = (
        await session.execute(
            sa.select(
                TaskQuestion.question, TaskQuestion.answer, TaskQuestion.status, TaskQuestion.id
            )
            .where(
                TaskQuestion.task_id == task.id,
                # решение по остановке приходит комментарием человека
                TaskQuestion.kind != "decision",
                sa.or_(
                    TaskQuestion.status == "open",
                    # отвеченный вопрос раньше выпадал из контекста — ответ не доезжал
                    sa.and_(
                        TaskQuestion.status == "answered",
                        TaskQuestion.answered_at > sa.func.now() - sa.text("interval '3 days'"),
                    ),
                ),
            )
            .order_by(TaskQuestion.created_at.desc())
            .limit(5)
        )
    ).all()
    if open_qs:
        lines = []
        for q_text, q_answer, _st, qid in open_qs:
            line = f"- [question:{str(qid)[:8]}] {q_text[:400]}"
            if (q_answer or "").strip():
                line += f" → ОТВЕТ ЧЕЛОВЕКА: {q_answer[:400]}"
            else:
                line += " → ответа пока нет: действуй по рекомендованному сценарию"
            lines.append(line)
        parts.append(
            "\n## Вопросы человеку и его ответы (ответы учитывай в работе)\n" + "\n".join(lines)
        )

    tail = (
        (
            await session.execute(
                sa.select(Chronicle.message)
                .where(Chronicle.task_id == task.id)
                .order_by(Chronicle.created_at.desc())
                .limit(12)
            )
        )
        .scalars()
        .all()
    )
    if tail:
        parts.append(
            "\n## Хроника (последние события)\n" + "\n".join(f"- {m[:240]}" for m in reversed(tail))
        )

    return "\n".join(parts)


async def _psi_review_bundle(session: AsyncSession, task: Task) -> str:
    """Минимальный контекст ревизора (ФТ-FNR15-08.3): документ ПСИ + параметры
    стенда. Терминал разрешён — шаги документа исполняются «как написано»."""
    import json
    from pathlib import Path

    from infrastructure.paths import host_to_container, task_repo_root
    from repository.models import Checklist, ChecklistItem

    rows = (
        await session.execute(
            sa.select(
                ChecklistItem.kind,
                ChecklistItem.position,
                ChecklistItem.text,
                ChecklistItem.psi_expected,
                ChecklistItem.psi_actual,
                ChecklistItem.status,
            )
            .join(Checklist, Checklist.id == ChecklistItem.checklist_id)
            .where(
                Checklist.task_id == task.id,
                Checklist.kind == "psi",
            )
            .order_by(ChecklistItem.position)
        )
    ).all()
    doc_lines: list[str] = []
    doc_n = 0
    # Маркеры подстановки (<ФЕ-КЛОНА>, <КОД>, <статус>…) в КОПИИ для ревизора
    # получают пояснение (инцидент AH-374 22.12: ревизор, которому запрещено
    # додумывать, честно помечал шаги с маркерами «невоспроизводим» — цикл
    # доработки обслуживал недоразумение с заглушками). В БД текст не трогается.
    marker_re = re.compile(r"<([^<>\n]{1,60})>")
    for kind, _pos, text, expected, actual, _status in rows:
        if kind == "heading":
            doc_lines.append(f"\n## {text}")
        elif kind == "item":
            doc_n += 1
            body = marker_re.sub(r"«\1» (значение подставится при прогоне)", text or "")
            doc_lines.append(f"\n### П.{doc_n} {body}")
            doc_lines.append(
                "Ожидаемый результат: "
                + (
                    marker_re.sub(r"«\1» (значение подставится при прогоне)", expected)
                    if expected
                    else "(не указано)"
                )
            )
            if actual:
                doc_lines.append(f"(прошлый факт: {actual[:200]})")

    parts = [
        "# Ревизия документа ПСИ (ФТ-FNR15-08)",
        "Ты — менеджер продукта БЕЗ инженерного бэкграунда. Твоя единственная задача —"
        " проверить, что документ ПСИ ниже ПОНЯТЕН и ВОСПРОИЗВОДИМ «как написано»:",
        "- исполняй шаги документа буквально, только то, что написано; ничего не додумывай;",
        "- НЕ читай исходный код проекта, историю задачи и прочие материалы — их у тебя нет;",
        "- пометки «(значение подставится при прогоне)» — НЕ дефект: это места, куда при"
        " реальном прогоне подставляются конкретные значения (адрес клона из вывода"
        " `scripts/sandbox.sh clone up`, код созданной задачи). Шаг с такой пометкой"
        " считается воспроизводимым, если из документа ясно, ОТКУДА значение возьмётся;"
        " невоспроизводим — только если источник значения не описан;",
        "- если шаг нельзя выполнить (не сказано, где выполнять; нет пароля; команда"
        " ссылается на то, чего нет) — фиксируй «П.N: невоспроизводим — причина»;",
        "- итог ревизии — в ОТЧЁТЕ прогона (последняя строка JSON): поля "
        '"psi_verdict": true|false и "psi_note": адресные причины по пунктам; '
        "POST и любые записи в живой конвейер запрещены — демон применит "
        "вердикт сам, рёбра M3b/M3c автоматические.",
        "- бюджет: уложись в 60 минут; застрял — psi_verdict=false с причинами.",
        "- чеклист ПСИ (kind=psi) — план документа, не твой: свои шаги ведёшь в kind=reviewer.",
        "\n## Документ ПСИ",
    ]
    from usecase.story.psi import registered_document_md

    # документ целиком (вводная часть с правилами и подготовкой + пункты): без
    # вводной ревизор отклонял ссылки на «Шаг 2б подготовки» (AH-384, v1–v3)
    full_md = await registered_document_md(session, task)
    if full_md:
        parts.append(marker_re.sub(r"«\1» (значение подставится при прогоне)", full_md))
    else:
        parts.append("\n".join(doc_lines) or "(документ пуст)")

    project = await session.get(Project, task.project_id)
    if project and project.path:
        stand_path = (
            Path(host_to_container(task_repo_root(project.path, task.repo_path)))
            / ".harness"
            / "stand.json"
        )
        if stand_path.exists():
            try:
                stand = json.loads(stand_path.read_text(encoding="utf-8"))
                parts.append(
                    "\n## Адреса и учётки стенда"
                    "\nИспользуй ТОЛЬКО их; порты/адреса из документа должны совпадать."
                )
                for name, info in stand.get("services", {}).items():
                    url = info.get("base_url") or info.get("dsn") or ""
                    parts.append(f"- {name}: `{url}`")
                for u in stand.get("auth", {}).get("test_users", [])[:5]:
                    parts.append(
                        f"- учётка {u.get('role', 'user')}: `{u.get('email')}` / "
                        f"`{u.get('password')}`"
                    )
            except Exception:  # noqa: BLE001
                parts.append("\n(stand.json нечитаем — продолжай по тексту документа)")
    return "\n\n".join(parts)
