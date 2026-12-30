"""Инструмент create_tasks раннера (AH-196): дети истории по ходу работы.

Вынесено из VerificationMixin (лимит длины файла); CreateTasksToolMixin
подключается в Daemon. Валидация плана детей FNR-22 — child_plan_rules."""

from __future__ import annotations

import sqlalchemy as sa
from repository.models import Project, Task, User

from daemon.scheduler.helpers import (
    CHILD_TAGS_TOTAL_LIMIT,
    _chronicle,
    active_child_titles,
    fit_child_title,
    norm_task_title,
    normalize_child_tags,
)


class CreateTasksToolMixin:
    def _create_tasks_factory(self, task, agent_id, cfg: dict | None = None):
        """create_tasks(tasks) для раннера (AH-196): дети истории создаются ПО ХОДУ
        РАБОТЫ — та же доменная логика, что у блока tasks_create отчёта (AH-195):
        доменный create_task от агента прогона минует модерацию (дети сразу todo),
        коды — очередные номера проекта, идемпотентность по нормализованному
        title — общий хелпер с отчётом (helpers.active_child_titles). Колбэк
        открывает свою сессию; задача прогона не история — ошибка инструмента.

        25.12.2026 (план «конвейер без владельца», B-1.4/2.2/2.3): постановка
        ребёнка проверяется на полноту (daemon.task_spec_check), теги контура
        обязательны, порядок — полем depends_on (заголовки или коды): связь
        blocked_by заводится сразу, и автостарт не берёт ребёнка до готовности
        основы (AH-384: AUTO_START взял всех 8 детей за 35 секунд)."""
        cfg_spec_mode = (cfg or {}).get("daemon.task_spec_check") or "strict"

        async def create_tasks(tasks: list[dict]) -> dict:
            from domain.model.validators import DomainError
            from usecase.story.reference import is_story
            from usecase.task.create_task import CreateTaskInput, create_task

            async with self._maker() as s:
                story = (
                    await s.execute(sa.select(Task).where(Task.id == task.id))
                ).scalar_one_or_none()
                if story is not None and story.story_id and not await is_story(s, story):
                    # ребёнок истории: заявка на исправление проверок приёмки или
                    # связанные задачи (изыскание, выделенная часть работы)
                    from daemon.scheduler.acceptance_request import (
                        ACCEPTANCE_TAG,
                        create_acceptance_request,
                    )

                    if any(
                        isinstance(i, dict)
                        and ACCEPTANCE_TAG in normalize_child_tags(i.get("tags"))
                        for i in tasks
                    ):
                        return await create_acceptance_request(
                            self._maker, task.id, agent_id, tasks, cfg_spec_mode
                        )
                    from daemon.scheduler.linked_tasks import create_linked_tasks

                    return await create_linked_tasks(
                        self._maker, task.id, agent_id, tasks, cfg_spec_mode
                    )
                if story is None or not await is_story(s, story):
                    raise ValueError(
                        "Задача прогона не история — подзадачи создаются только у истории"
                    )
                project = await s.get(Project, story.project_id)
                if project is None:
                    raise ValueError("Проект истории не найден")
                agent = await s.get(User, agent_id)
                if agent is None:
                    raise ValueError("Агент прогона не найден")
                # простые значения до цикла: create_task коммитит сессию
                story_id, story_code, story_priority = story.id, story.code, story.priority
                mnemonic = project.mnemonic
                active = await active_child_titles(s, story_id)
                created: list[dict] = []
                skipped: list[str] = []
                failed: list[str] = [
                    f"элемент не объект: {str(i)[:80]}" for i in tasks if not isinstance(i, dict)
                ]
                pending_deps: list[tuple[str, list[str]]] = []
                # FNR-22: план детей — покрытие критериев, приёмка первой, порядок, охват
                from daemon.scheduler.child_plan_rules import check_children_batch

                plan = await check_children_batch(s, story, tasks, cfg_spec_mode)
                if plan.blocked:
                    failed.append("дети не созданы — " + plan.report())
                for item in [] if plan.blocked else plan.items:
                    title = norm_task_title(str(item.get("title") or ""))
                    title, desc = fit_child_title(title, str(item.get("description_md") or ""))
                    if not title:
                        failed.append("пустой title")
                        continue
                    if title in active:
                        skipped.append(title)
                        continue
                    # B-1.4 (решение владельца 25.12): постановка ребёнка —
                    # самостоятельная и полная; неполную возвращаем агенту с
                    # перечнем недостающего (исправит в той же сессии)
                    spec_mode = (cfg_spec_mode or "strict").strip().lower()
                    if spec_mode in ("strict", "warn"):
                        from domain.model.task_spec import check_task_spec

                        tags_in = normalize_child_tags(item.get("tags"))
                        spec = check_task_spec(desc, tags_in)
                        if not set(tags_in) & {"ui", "backend", "db"}:
                            spec.ok = False
                            spec.problems.append(
                                "нет тега контура (ui | backend | db) — по нему демон "
                                "поднимает стенд задачи"
                            )
                        extra = plan.item_problems(item)
                        spec.problems += extra
                        spec.ok = spec.ok and not extra
                        if not spec.ok and spec_mode == "strict":
                            failed.append(f"«{title[:80]}» — {spec.message()}")
                            continue
                    priority = item.get("priority")
                    if priority not in ("low", "medium", "high", "critical"):
                        priority = story_priority  # нет/битый — дефолт: приоритет истории
                    try:
                        child = await create_task(
                            s,
                            agent,
                            CreateTaskInput(
                                project_mnemonic=mnemonic,
                                type_key=item.get("type_key") or "common_task",
                                title=title,
                                priority=priority,
                                author_tag="by_ai",
                                # AH-378: теги ребёнка по ходу работы; та же
                                # нормализация, что у блока tasks_create отчёта
                                tags=normalize_child_tags(item.get("tags")),
                                max_tags=CHILD_TAGS_TOTAL_LIMIT,
                                description_md=desc,
                                story_code=story_code,
                            ),
                        )
                    except DomainError as err:  # noqa: PERF203 — один элемент не роняет остальные
                        failed.append(f"«{title[:80]}» — {err.message}")
                        continue
                    await plan.after_create(s, child, item)
                    created.append({"code": child.code, "title": title})
                    active.add(title)  # повтор title внутри одного вызова — тоже дубль
                    deps = item.get("depends_on") or []
                    if isinstance(deps, str):
                        deps = [deps]
                    if deps:
                        pending_deps.append((child.code, [str(d) for d in deps]))
                # B-2.2: связи «заблокирована до» — после создания всех детей
                # вызова (зависимость может указывать на соседа по заголовку)
                from daemon.scheduler.child_deps import _link_child_dependencies

                pending_deps += plan.acceptance_deps()
                linked = await _link_child_dependencies(s, pending_deps, created, failed)
                if plan.warnings:
                    s.add(_chronicle(story_id, "agent", "План детей: " + plan.report()[:600]))
                s.add(
                    _chronicle(
                        story_id,
                        "agent",
                        f"Подзадачи созданы агентом по ходу работы (create_tasks: "
                        f"{len(created)} шт., пропущено дублей {len(skipped)}"
                        + (f", связей «после» {linked}" if linked else "")
                        + ")",
                    )
                )
                if failed:
                    s.add(
                        _chronicle(
                            story_id,
                            "agent",
                            "Не созданы подзадачи: " + "; ".join(failed)[:600],
                        )
                    )
                await s.commit()
                return {"created": created, "skipped": skipped, "failed": failed}

        return create_tasks
