"""Проверка плана детей истории при создании агентом (СТ FNR-22 4.2.2–4.2.4, 4.6.2).

Правила пакета (весь вызов create_tasks / блок tasks_create отчёта):
- правила истории не длиннее 8000 знаков — иначе дети не создаются (4.2.2 п.2);
- каждый критерий приёмки истории указан у ребёнка «AC истории N» или помечен
  «уровень истории» в плане (4.2.2 п.3);
- у новой декомпозиции первым идёт ребёнок «Проверки приёмки» (тег acceptance),
  остальные дети получают связь «заблокирована до» на него (4.2.4 п.1);
- порядок словами («основа первой», «после задачи…») без связей отклоняется (4.2.3 п.3).
Правило элемента: у ребёнка истории объявлен охват файлов file_scope (4.6.2 п.5).

Режим — daemon.task_spec_check: strict (отказ), warn (запись в хронику), off.
Задачи, которые заводит сам демон (задача догона, 4.6.1), сюда не попадают.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import sqlalchemy as sa
from domain.model.story_rules import (
    RULES_MAX_CHARS,
    criteria_refs,
    normalize_scope,
    order_phrases,
    story_criteria,
    story_level_in_story,
    story_level_refs,
)
from repository.models import Project, Tag, Task, TaskRelation, TaskTag
from sqlalchemy.orm import aliased

ACCEPTANCE_TAG = "acceptance"
_CLOSED = ("canceled",)


def _tags(item: dict) -> set[str]:
    raw = item.get("tags") or []
    if isinstance(raw, str):
        raw = [raw]
    return {str(t).strip().lstrip("#").lower() for t in raw if isinstance(t, str)}


def is_acceptance_item(item: dict) -> bool:
    return ACCEPTANCE_TAG in _tags(item)


def _deps(item: dict) -> list[str]:
    deps = item.get("depends_on") or []
    if isinstance(deps, str):
        deps = [deps]
    return [str(d) for d in deps if str(d).strip()] if isinstance(deps, list) else []


@dataclass
class ChildPlan:
    """Решение по пакету. items — элементы в порядке создания (приёмка первой)."""

    mode: str
    story_code: str
    story_id: object
    items: list[dict]
    rejected: list[str] = field(default_factory=list)  # отказ пакета целиком
    warnings: list[str] = field(default_factory=list)
    acceptance_code: str | None = None  # существующая или созданная в пакете
    created_non_acceptance: list[str] = field(default_factory=list)

    @property
    def blocked(self) -> bool:
        return self.mode == "strict" and bool(self.rejected)

    def item_problems(self, item: dict) -> list[str]:
        """Проблемы элемента (охват файлов); в strict элемент не создаётся."""
        if self.mode == "off":
            return []
        scope, problems = normalize_scope(item.get("file_scope"))
        if not scope and not is_acceptance_item(item):
            problems.append(
                "нет file_scope — охват файлов (шаблоны путей от корня репозитория), "
                "которые задача будет менять: по нему автостарт не пускает параллельно "
                "задачи с общим горячим файлом (СТ FNR-22 4.6.2)"
            )
        return problems

    def scope_for(self, item: dict) -> list[str] | None:
        scope, _ = normalize_scope(item.get("file_scope"))
        if not scope and is_acceptance_item(item):
            scope = [f".harness/acceptance/{self.story_code}/**"]
        return scope or None

    async def after_create(self, session, child, item: dict) -> None:
        """child — результат create_task (code, id); охват пишется в задачу."""
        scope = self.scope_for(item)
        if scope:
            await session.execute(
                sa.update(Task).where(Task.id == child.id).values(file_scope=scope)
            )
        if is_acceptance_item(item) and self.acceptance_code is None:
            self.acceptance_code = child.code
        elif not is_acceptance_item(item):
            self.created_non_acceptance.append(child.code)

    def acceptance_deps(self) -> list[tuple[str, list[str]]]:
        """Связи «ребёнок → Проверки приёмки» для созданных в пакете детей."""
        if not self.acceptance_code:
            return []
        return [(code, [self.acceptance_code]) for code in self.created_non_acceptance]

    def report(self) -> str:
        return "; ".join(self.rejected + self.warnings)


async def _children(session, story_id) -> list[tuple]:
    return (
        await session.execute(
            sa.select(Task.id, Task.code, Task.description_md)
            .where(Task.story_id == story_id, Task.status_key.notin_(_CLOSED))
            .order_by(Task.code)
        )
    ).all()


async def _acceptance_child(session, story_id) -> str | None:
    return (
        await session.execute(
            sa.select(Task.code)
            .join(TaskTag, TaskTag.task_id == Task.id)
            .join(Tag, Tag.id == TaskTag.tag_id)
            .where(
                Task.story_id == story_id,
                Task.status_key.notin_(_CLOSED),
                Tag.label == ACCEPTANCE_TAG,
            )
            .order_by(Task.code)
            .limit(1)
        )
    ).scalar_one_or_none()


async def _explicit_links(session, child_ids: list, acceptance_code: str | None) -> int:
    """Связи blocked_by между детьми истории, кроме связей на «Проверки приёмки»."""
    if not child_ids:
        return 0
    target = aliased(Task)
    q = (
        sa.select(sa.func.count())
        .select_from(TaskRelation)
        .join(target, target.id == TaskRelation.to_task)
        .where(
            TaskRelation.from_task.in_(child_ids),
            TaskRelation.to_task.in_(child_ids),
            TaskRelation.kind == "blocked_by",
        )
    )
    if acceptance_code:
        q = q.where(target.code != acceptance_code)
    return (await session.execute(q)).scalar_one()


def _plan_text(project: Project | None, story: Task) -> str:
    """План декомпозиции в досье истории: .harness/plans/<код>/plan.md и/или
    <досье>/plan.md. Нет файла — пусто."""
    if project is None or not project.path:
        return ""
    from infrastructure.paths import host_to_container, task_repo_root

    root = Path(host_to_container(task_repo_root(project.path, story.repo_path)))
    texts = []
    candidates = [root / ".harness" / "plans" / story.code / "plan.md"]
    if story.dossier_path:
        candidates.append(root / story.dossier_path / "plan.md")
    for path in candidates:
        try:
            if path.is_file():
                texts.append(path.read_text(encoding="utf-8", errors="replace")[:200_000])
        except OSError:
            continue
    return "\n".join(texts)


async def check_children_batch(session, story: Task, items: list, mode: str) -> ChildPlan:
    """mode — daemon.task_spec_check из настроек тика (strict | warn | off)."""
    from usecase.task.story_rules_block import story_rules

    mode = (mode or "strict").strip().lower()
    good = [i for i in items if isinstance(i, dict)]
    # «Проверки приёмки» создаются первыми: их код — цель связей остальных
    good.sort(key=lambda i: 0 if is_acceptance_item(i) else 1)
    plan = ChildPlan(mode=mode, story_code=story.code, story_id=story.id, items=good)
    if mode == "off":
        return plan
    problems: list[str] = []

    rules = await story_rules(session, story)
    if len(rules) > RULES_MAX_CHARS:
        problems.append(
            f"правила истории {len(rules)} знаков — больше {RULES_MAX_CHARS}: они входят "
            "в контекст каждого ребёнка дословно, сократить их должен постановщик истории "
            "(разделы «Правила истории», «Решения владельца», «Как переносить», "
            "«Критерии приёмки», «Разрешённые отклонения»)"
        )

    existing = await _children(session, story.id)
    fresh = not existing
    plan.acceptance_code = await _acceptance_child(session, story.id)
    acc_items = [i for i in good if is_acceptance_item(i)]
    if len(acc_items) > 1:
        problems.append(
            "у истории одна задача «Проверки приёмки» (тег acceptance), в пакете их больше"
        )
    if plan.acceptance_code and acc_items:
        problems.append(
            f"у истории уже есть «Проверки приёмки» {plan.acceptance_code} — вторую не заводи"
        )
    if fresh and not plan.acceptance_code and not acc_items:
        problems.append(
            "первым ребёнком истории — «Проверки приёмки» (тег acceptance): её агент до старта "
            "остальных превращает критерии истории и детей в исполняемые проверки "
            "(.harness/acceptance/<код истории>/), остальные дети ждут её (СТ FNR-22 4.2.4)"
        )

    project = await session.get(Project, story.project_id)
    plan_text = _plan_text(project, story)
    criteria = story_criteria(story.description_md or "")
    if criteria:
        texts = [
            str(i.get("description_md") or "") + "\n" + str(i.get("title") or "") for i in good
        ]
        texts += [desc or "" for _id, _code, desc in existing]
        covered: set[int] = set()
        for text in texts:
            covered |= criteria_refs(text)
        story_level = story_level_in_story(story.description_md or "") | story_level_refs(plan_text)
        for text in texts:
            story_level |= story_level_refs(text)
        missing = [n for n in criteria if n not in covered and n not in story_level]
        if missing:
            refs = ", ".join(f"AC истории {n}" for n in missing)
            problems.append(
                f"критерии истории без исполнителя: {refs} — укажи «AC истории N» в постановке "
                "ребёнка, который его выполняет, или пометь «уровень истории» в плане "
                "(его проверит пакет приёмки истории); детей создавай одним вызовом"
            )

    phrases: list[str] = []
    for i in good:
        phrases += order_phrases(str(i.get("description_md") or ""))
    if fresh:
        phrases += order_phrases(plan_text)
    if phrases:
        declared = any(_deps(i) for i in good)
        if not declared:
            ids = [cid for cid, _c, _d in existing]
            declared = await _explicit_links(session, ids, plan.acceptance_code) > 0
        if not declared:
            sample = ", ".join(f"«{p}»" for p in dict.fromkeys(phrases).keys())
            problems.append(
                f"порядок задан словами ({sample[:200]}), а связей нет — задай depends_on у "
                "зависимых детей: автостарт уважает только связи, не слова плана (СТ FNR-22 4.2.3)"
            )

    if mode == "strict":
        plan.rejected = problems
    else:
        plan.warnings = problems
    return plan


async def link_after(session, plan: ChildPlan) -> list[str]:
    """Хвост пакета для блока tasks_create отчёта: отказ пакета, связи на
    «Проверки приёмки», предупреждения режима warn — в хронику истории."""
    from daemon.scheduler.child_deps import _link_child_dependencies
    from daemon.scheduler.helpers import _chronicle

    if plan.blocked:
        return ["дети не созданы — " + plan.report()]
    failed: list[str] = []
    await _link_child_dependencies(session, plan.acceptance_deps(), [], failed)
    if plan.warnings:
        session.add(_chronicle(plan.story_id, "agent", "План детей: " + plan.report()[:600]))
    return failed
