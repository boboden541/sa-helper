"""Пакет приёмки истории силами демона (СТ FNR-22 4.2.5; 4.1.2 п. 7).

Перед вливанием ребёнка демон строит предварительное слияние, поднимает стенд
истории по паспорту и исполняет проверки области `story`; после вливания тот же
пакет исполняется на вершине ветки истории. Прогоны идут фоновыми заданиями
вне тика (визуальная сверка — минуты): вливание откладывается в очередь, пока
пачка для пары «вершина истории + вершина ребёнка» не готова.

Миксин StoryPackMixin подключается в Daemon (core)."""

from __future__ import annotations

import asyncio
import dataclasses
import inspect
import logging
import re
import uuid
from dataclasses import dataclass, field
from pathlib import Path

import sqlalchemy as sa
from infrastructure.git.worktree import GitError, MergeConflict, _git
from repository.models import Project, Task, TaskCheck
from usecase.story.story_pack import (
    PENDING_CHECK,
    PENDING_TEXT,
    STORY_BRANCH_LABEL,
    PackBatch,
    batch_ref,
    failed_titles,
    latest_batch,
    premerge_label,
    story_pack_state,
)

from daemon.checks import CheckConfigError, CheckDef, CheckOutcome, load_checks, run_check
from daemon.scheduler.helpers import _chronicle

log = logging.getLogger("daemon")
_AC_REF = re.compile(r"AC\s+истории\s+(\d+)", re.I)


class StoryPackPending(GitError):
    """Пачка предварительного слияния ещё исполняется — вливание откладывается."""


@dataclass
class PackRegression:
    """Регрессия пакета на предварительном слиянии (4.2.5 п. 2)."""

    task_code: str
    batch_id: uuid.UUID
    failed: list[str] = field(default_factory=list)


class StoryPackRegression(MergeConflict):
    """Вливание ломает зелёную проверку истории — ребёнок возвращается в работу.
    violations — PackRegression (точки вливания передают его в _return_on_conflict)."""

    def __init__(self, regression: PackRegression) -> None:
        super().__init__(
            f"Вливание остановлено: ломает проверки истории ({', '.join(regression.failed[:5])})",
            [],
        )
        self.violations = regression


def _now():
    import datetime as dt

    # момент записи, а не начала транзакции: порядок пачек истории — по created_at
    return dt.datetime.now(dt.timezone.utc)


def _unknown(defn_id: str, title: str, reason: str) -> CheckOutcome:
    return CheckOutcome(check=defn_id, title=title, passed=False, unknowns=[reason])


def _criterion_numbers(text: str | None) -> set[str]:
    return set(_AC_REF.findall(text or ""))


def regressions(baseline: PackBatch | None, batch: PackBatch) -> list[str]:
    """Проверки, зелёные в последней пачке ветки истории и явно красные теперь."""
    if baseline is None:
        return []
    before = baseline.by_check()
    return [
        row.title
        for check, row in batch.by_check().items()
        if row.red and check in before and before[check].green
    ]


def _raw_criteria(root: str) -> dict[str, str]:
    """Поле criterion проверок декларации проекта («AC истории N»): CheckDef его
    может не нести — читается из файла напрямую."""
    import json

    try:
        data = json.loads((Path(root) / ".harness" / "checks.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    items = data.get("checks") if isinstance(data, dict) else data
    return {
        str(i.get("id")): str(i["criterion"])
        for i in (items if isinstance(items, list) else [])
        if isinstance(i, dict) and i.get("criterion")
    }


async def _load_acceptance(root: str, story_code: str, story_branch: str) -> list[CheckDef]:
    """Проверки приёмки истории из ветки истории (контракт G3: daemon.acceptance)."""
    try:
        from daemon.acceptance import load_story_acceptance_checks  # type: ignore[import-not-found]
    except ImportError:
        return []
    res = load_story_acceptance_checks(root, story_code, story_branch)
    if inspect.isawaitable(res):
        res = await res
    if isinstance(res, tuple) and res and isinstance(res[0], list):
        res = res[0]
    return [d for d in (res or []) if isinstance(d, CheckDef)]


class StoryPackMixin:
    def _pack_state(self) -> tuple[dict, dict]:
        jobs = getattr(self, "_story_pack_jobs", None)
        if jobs is None:
            jobs, self._story_pack_jobs = {}, {}
            self._story_pack_locks = {}
            jobs = self._story_pack_jobs
        return jobs, self._story_pack_locks

    def _start_pack_job(self, key: str, factory) -> asyncio.Task | None:
        jobs, _locks = self._pack_state()
        running = jobs.get(key)
        if running is not None and not running.done():
            return running
        task = asyncio.create_task(factory())
        jobs[key] = task
        return task

    def _pack_lock(self, story_id) -> asyncio.Lock:
        _jobs, locks = self._pack_state()
        return locks.setdefault(str(story_id), asyncio.Lock())

    async def _story_pack_defs(
        self, root: str, story_code: str, story_branch: str
    ) -> tuple[list[CheckDef], str | None]:
        """Проверки области story: декларация основной копии проекта и
        проверки приёмки истории из её ветки. ([], None) — пакета нет."""
        error: str | None = None
        try:
            own = [d for d in load_checks(Path(root)) if d.scope == "story"]
        except CheckConfigError as err:
            own, error = [], str(err)
        try:
            acc = [d for d in await _load_acceptance(root, story_code, story_branch)]
        except CheckConfigError as err:
            acc, error = [], str(err)
        seen: set[str] = set()
        defs = []
        for d in own + [d for d in acc if d.scope in ("story", "")]:
            if d.id not in seen:
                seen.add(d.id)
                defs.append(d)
        return defs, error

    # --- точка вливания ----------------------------------------------------

    async def _story_pack_gate(self, session, story, task, refs) -> PackBatch | None:
        """Пачка предварительного слияния для текущих вершин или отложить вливание.
        None — у истории нет пакета приёмки (вливание как раньше)."""
        root = str(refs.root)
        defs, error = await self._story_pack_defs(root, story.code, refs.story_branch)
        if not defs and not error:
            return None
        story_head = await _git(["rev-parse", f"refs/heads/{refs.story_branch}"], cwd=Path(root))
        task_head = await _git(["rev-parse", f"refs/heads/{refs.branch}"], cwd=Path(root))
        batch = await latest_batch(session, story.id, label=premerge_label(task.code))
        heads = {"story_head": story_head, "task_head": task_head, "task": task.code}
        if batch is None or batch.meta.get("premerge") != heads:
            project_id, story_id = story.project_id, story.id
            story_branch = refs.story_branch

            def factory():
                return self._premerge_job(project_id, story_id, root, story_branch, heads)

            self._start_pack_job(f"{story.code}:pre:{task.code}", factory)
            raise StoryPackPending(
                f"пакет приёмки истории {story.code} исполняется на предварительном слиянии "
                f"{task.code} — вливание после результата"
            )
        baseline = await latest_batch(
            session, story.id, label=STORY_BRANCH_LABEL, skip_pending=True
        )
        broken = regressions(baseline, batch)
        if broken:
            raise StoryPackRegression(PackRegression(task.code, batch.batch_id, broken))
        return batch

    async def _sibling_checks_green(self, session, story, batch, violations) -> set[str]:
        """4.1.2 п. 7: соседи, чьи проверки (по «AC истории N» в их постановке)
        зелёные на предварительном слиянии — удаление их работы допускается."""
        if batch is None:
            return set()
        rows = batch.by_check()
        allowed: set[str] = set()
        for code in sorted({v.sibling for v in violations}):
            desc = (
                await session.execute(
                    sa.select(Task.description_md).where(
                        Task.code == code, Task.story_id == story.id
                    )
                )
            ).scalar_one_or_none()
            nums = _criterion_numbers(desc)
            mine = [
                r
                for r in rows.values()
                if _criterion_numbers(str((r.artifacts or {}).get("criterion") or "")) & nums
            ]
            if mine and all(r.green for r in mine):
                allowed.add(code)
        return allowed

    def _mark_story_branch_pending(self, session, story, head: str) -> None:
        """Пачка-заглушка «исполняется»: гейт не открывается по прошлой пачке."""
        session.add(
            TaskCheck(
                task_id=story.id,
                batch_id=uuid.uuid4(),
                origin="daemon",
                check=PENDING_CHECK,
                title="Пакет приёмки истории",
                passed=False,
                unknowns=[PENDING_TEXT],
                artifacts={"pending": True, "head": head},
                batch_label=STORY_BRANCH_LABEL,
                created_at=_now(),
            )
        )

    def _schedule_story_branch_pack(self, story, root: str, story_branch: str, head: str):
        project_id, story_id = story.project_id, story.id

        def factory():
            return self._story_branch_job(project_id, story_id, root, story_branch, head)

        return self._start_pack_job(f"{story.code}:branch", factory)

    # --- фоновые прогоны ---------------------------------------------------

    async def _premerge_job(self, project_id, story_id, root: str, story_branch: str, heads: dict):
        try:
            await self._premerge_job_body(project_id, story_id, root, story_branch, heads)
        except Exception as err:  # noqa: BLE001 — сбой задания = неизвестность, не вечное ожидание
            log.warning("пакет истории (предварительное слияние) упал", exc_info=True)
            await self._record_job_failure(
                story_id, premerge_label(heads["task"]), {"premerge": heads}, err
            )

    async def _story_branch_job(self, project_id, story_id, root: str, story_branch: str, head):
        try:
            await self._story_branch_job_body(project_id, story_id, root, story_branch, head)
        except Exception as err:  # noqa: BLE001
            log.warning("пакет истории (ветка истории) упал", exc_info=True)
            await self._record_job_failure(story_id, STORY_BRANCH_LABEL, {"head": head}, err)

    async def _record_job_failure(self, story_id, label: str, meta: dict, err) -> None:
        async with self._maker() as session:
            story = await session.get(Task, story_id)
            outcome = _unknown("story-pack", "Пакет приёмки истории", f"сбой прогона: {err}"[:300])
            self._record_pack(session, story, [outcome], label, meta, [])
            await session.commit()

    async def _premerge_job_body(
        self, project_id, story_id, root: str, story_branch: str, heads: dict
    ):
        from daemon.scheduler.pack_worktree import (
            drop_worktree,
            pack_worktree_path,
            premerge_worktree,
        )

        async with self._pack_lock(story_id):
            async with self._maker() as session:
                story = await session.get(Task, story_id)
                defs, error = await self._story_pack_defs(root, story.code, story_branch)
                wt = pack_worktree_path(root, story.code, "pre")
                ok, reason = await premerge_worktree(
                    root, wt, heads["story_head"], heads["task_head"]
                )
                try:
                    outcomes = (
                        await self._exec_pack(session, story, root, wt, defs, error)
                        if ok
                        else [_unknown("premerge", "Предварительное слияние", reason)]
                    )
                finally:
                    await drop_worktree(root, wt)
                label = premerge_label(heads["task"])
                batch_id = self._record_pack(
                    session, story, outcomes, label, {"premerge": heads}, defs, root
                )
                await session.flush()
                batch = await latest_batch(session, story.id, label=label)
                baseline = await latest_batch(
                    session, story.id, label=STORY_BRANCH_LABEL, skip_pending=True
                )
                broken = regressions(baseline, batch) if batch else []
                waiting = [
                    t for t in failed_titles(batch, 20) if t.split(" (неизвестно")[0] not in broken
                ]
                passed = sum(1 for o in outcomes if o.passed and not o.unknowns)
                note = (
                    f"Пакет приёмки истории на предварительном слиянии {heads['task']} "
                    f"({batch_ref(batch_id)}): пройдено {passed} из {len(outcomes)}"
                )
                if broken:
                    note += f"; регрессия: {', '.join(broken[:5])} — вливание будет остановлено"
                if waiting:
                    note += f"; ожидается от детей: {', '.join(waiting[:8])}"
                session.add(_chronicle(story.id, "STORY_PACK", note[:1500]))
                await session.commit()

    async def _story_branch_job_body(
        self, project_id, story_id, root: str, story_branch: str, head: str
    ):
        from daemon.scheduler.pack_worktree import (
            detached_worktree,
            drop_worktree,
            pack_worktree_path,
        )

        async with self._pack_lock(story_id):
            async with self._maker() as session:
                story = await session.get(Task, story_id)
                defs, error = await self._story_pack_defs(root, story.code, story_branch)
                wt = pack_worktree_path(root, story.code, "branch")
                ok, reason = await detached_worktree(root, wt, head)
                try:
                    outcomes = (
                        await self._exec_pack(session, story, root, wt, defs, error)
                        if ok
                        else [_unknown("story-branch", "Снимок ветки истории", reason)]
                    )
                finally:
                    await drop_worktree(root, wt)
                if not outcomes:
                    outcomes = [_unknown("story-pack", "Пакет приёмки истории", "проверок нет")]
                batch_id = self._record_pack(
                    session, story, outcomes, STORY_BRANCH_LABEL, {"head": head}, defs, root
                )
                passed = sum(1 for o in outcomes if o.passed and not o.unknowns)
                session.add(
                    _chronicle(
                        story.id,
                        "STORY_PACK",
                        f"Пакет приёмки на ветке истории ({batch_ref(batch_id)}, {head[:10]}): "
                        f"пройдено {passed} из {len(outcomes)}",
                    )
                )
                await session.commit()

    async def _exec_pack(
        self, session, story, root: str, cwd: Path, defs: list[CheckDef], error: str | None
    ) -> list[CheckOutcome]:
        """Стенд истории по паспорту и проверки по очереди; явный провал
        повторяется один раз (нестабильные браузерные проверки, раздел 7 СТ)."""
        from infrastructure.passport import load_passport, passport_problem

        from daemon.scheduler.stand_passport import STAND_REF_PREFIX, bring_up, stand_check_env

        out = [_unknown("checks-config", "Файл проверок истории", error)] if error else []
        if not defs:
            return out
        problem = passport_problem(root)
        if problem:
            return out + [_unknown(d.id, d.title, problem) for d in defs]
        passport = load_passport(root)
        await session.commit()
        up = await bring_up(passport, root, story.code)
        await session.execute(
            sa.text(
                "INSERT INTO qa_resource (id, run_id, task_id, kind, ref, note) "
                "VALUES (gen_random_uuid(), NULL, :t, 'stack', :ref, :n) "
                "ON CONFLICT (kind, ref) DO UPDATE SET task_id = :t, note = :n, "
                "reaped_at = NULL, reaped_by = NULL"
            ),
            {
                "t": str(story.id),
                "ref": f"{STAND_REF_PREFIX}{story.code}",
                "n": "стенд истории (пакет приёмки): живёт до закрытия истории",
            },
        )
        await session.commit()
        if not up.ok:
            return out + [_unknown(d.id, d.title, up.reason) for d in defs]
        secret = None
        if passport.auth_secret_key:
            secret = (
                await session.execute(
                    sa.text("SELECT value FROM app_setting WHERE key = :k"),
                    {"k": passport.auth_secret_key},
                )
            ).scalar_one_or_none()
        env = stand_check_env(passport, up.values, secret)
        raw = (
            await session.execute(
                sa.text("SELECT value FROM app_setting WHERE key = 'daemon.check_timeout_seconds'")
            )
        ).scalar_one_or_none()
        default_timeout = int(raw or 600)
        vctx = await self._pack_kind_context(session, story, root, up.values)
        for d in defs:
            if d.kind == "design_review":
                continue  # дизайн-ревью — после пачки, по свежим визуальным сверкам
            cmd = d.cmd
            for key in ("web", "api", "code"):
                cmd = cmd.replace("{" + key + "}", up.values.get(key, ""))
            prepared = dataclasses.replace(d, cmd=cmd, env={**d.env, **env})
            timeout = d.timeout_sec if d.timeout_sec != 600 else default_timeout
            result = await self._pack_check(prepared, cwd, timeout, vctx)
            if not result.passed and not result.unknowns:
                again = await self._pack_check(prepared, cwd, timeout, vctx)
                if again.passed and not again.unknowns:
                    result = again
            out.append(result)
        from daemon.config import load_daemon_settings
        from daemon.scheduler.design_review import run_design_reviews

        cfg = await load_daemon_settings(session)
        return out + await run_design_reviews(self, story, out, root, cfg)  # 4.3.3 п.1

    async def _pack_kind_context(self, session, story, root: str, values: dict):
        """Вложения истории и паспорт с адресами поднятого стенда истории."""
        from daemon.visual.runner import visual_context

        vctx = await visual_context(session, story, root)
        for key in ("web", "api"):
            vctx.passport[key] = values.get(key) or vctx.passport.get(key)
        return vctx

    async def _pack_check(self, defn, cwd: Path, timeout: int, vctx) -> CheckOutcome:
        if defn.kind == "visual":
            from daemon.visual.runner import run_visual_check

            return await run_visual_check(defn, cwd, timeout, vctx)
        return await run_check(defn, cwd, timeout, att_refs=vctx.att_refs)

    def _record_pack(
        self, session, story, outcomes, label: str, meta: dict, defs, root: str | None = None
    ) -> uuid.UUID:
        batch, at = uuid.uuid4(), _now()
        raw = _raw_criteria(root) if root else {}
        crit = {d.id: getattr(d, "criterion", None) or raw.get(d.id) for d in defs}
        for o in outcomes:
            art = dict(getattr(o, "artifacts", None) or {})
            if crit.get(o.check):
                art["criterion"] = crit[o.check]
            art.update(meta)
            session.add(
                TaskCheck(
                    task_id=story.id,
                    batch_id=batch,
                    origin="daemon",
                    check=o.check[:32],
                    title=o.title[:200],
                    passed=o.passed,
                    detail=(o.detail or "")[:4000] or None,
                    unknowns=o.unknowns or None,
                    duration_ms=o.duration_ms,
                    artifacts=art or None,
                    batch_label=label[:64],
                    created_at=at,
                )
            )
        return batch

    # --- тик: восстановление и отказ гейта ----------------------------------

    async def _tick_story_pack(self, session) -> int:
        """Пачка ветки истории «исполняется», а задания нет (перезапуск демона) —
        перезапуск; красная пачка при закрытых детях — одна запись и уведомление."""
        from domain.mirroring.predicates import CHILD_CLOSED
        from infrastructure.paths import host_to_container, task_repo_root
        from usecase.journal.notifications import raise_event
        from usecase.task.git_refs import stored_branch

        ids = (
            (
                await session.execute(
                    sa.select(TaskCheck.task_id)
                    .join(Task, Task.id == TaskCheck.task_id)
                    .where(
                        TaskCheck.batch_label.is_not(None),
                        Task.status_key.notin_(tuple(CHILD_CLOSED) + ("completed",)),
                    )
                    .distinct()
                )
            )
            .scalars()
            .all()
        )
        acted = 0
        jobs, _locks = self._pack_state()
        for story_id in ids:
            story = await session.get(Task, story_id)
            state = await story_pack_state(session, story_id)
            if state.startswith("pending"):
                running = jobs.get(f"{story.code}:branch")
                if running is not None and not running.done():
                    continue
                project = await session.get(Project, story.project_id)
                branch = await stored_branch(session, story.id)
                if not project or not project.path or not branch:
                    continue
                root = host_to_container(task_repo_root(project.path, story.repo_path))
                try:
                    head = await _git(["rev-parse", f"refs/heads/{branch}"], cwd=Path(root))
                except GitError:
                    continue
                self._schedule_story_branch_pack(story, root, branch, head)
                acted += 1
                continue
            if not state.startswith("red:"):
                continue
            open_children = (
                await session.execute(
                    sa.select(sa.func.count()).where(
                        Task.story_id == story_id, Task.status_key.notin_(tuple(CHILD_CLOSED))
                    )
                )
            ).scalar_one()
            total = (
                await session.execute(sa.select(sa.func.count()).where(Task.story_id == story_id))
            ).scalar_one()
            if open_children or not total:
                continue
            batch = await latest_batch(session, story_id, label=STORY_BRANCH_LABEL)
            ref = batch_ref(batch.batch_id)
            noted = (
                await session.execute(
                    sa.text(
                        "SELECT count(*) FROM chronicle WHERE task_id = :t "
                        "AND rule_code = 'STORY_PACK' AND message LIKE :m"
                    ),
                    {"t": str(story_id), "m": f"Переход к ПСИ закрыт%{ref}%"},
                )
            ).scalar_one()
            if noted:
                continue
            failed = ", ".join(failed_titles(batch))
            message = (
                f"Переход к ПСИ закрыт: все дочерние закрыты, но пакет приёмки истории "
                f"красный ({ref}) — не пройдены: {failed}. Нужны доработки дочерними задачами"
            )
            session.add(_chronicle(story_id, "STORY_PACK", message[:1500]))
            await raise_event(session, story.code, "story_pack_red", message[:500])
            await session.commit()
            acted += 1
        return acted
