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
from daemon.scheduler.pack_run import guarded_checks, run_pack_checks, scope_row

log = logging.getLogger("daemon")
_AC_REF = re.compile(r"AC\s+истории\s+(\d+)", re.I)
_NEED_WORK = "Нужны доработки дочерними задачами"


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


async def _load_acceptance(
    root: str, story_code: str, story_branch: str, children: list[tuple[str, str]]
) -> tuple[list[CheckDef], dict[str, str]]:
    """Проверки каталога приёмки истории для пакета (4.2.4 п. 3, 4.2.5): область
    story, проверки, не привязанные к детям (по полю tasks и «AC истории N» в
    постановках детей), и визуальные сверки — вид экрана зависит от слитого целого.
    Вторым значением — критерии проверок («AC истории N») для пачки."""
    from daemon.acceptance import (
        acceptance_dir,
        bind_dir,
        checks_for_child,
        read_story_acceptance,
    )

    spec = await read_story_acceptance(root, story_code, story_branch)
    if spec is None:
        return [], {}
    bound: set[str] = set()
    for code, desc in children:
        bound |= {d.id for d in checks_for_child(spec, code, desc)}
    chosen = [
        d
        for d in spec.checks
        if d.kind != "design_review"  # дизайн-ревью — после пачки (run_design_reviews)
        and (d.scope == "story" or d.kind == "visual" or d.id not in bound)
    ]
    defs = bind_dir(chosen, story_code, "{cwd}/" + acceptance_dir(story_code))
    return defs, dict(spec.criteria)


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
        self, root: str, story_code: str, story_branch: str, children=()
    ) -> tuple[list[CheckDef], str | None, dict[str, str]]:
        """Проверки пакета истории: область story декларации основной копии и
        проверки каталога приёмки из ветки истории. ([], None, {}) — пакета нет.
        Третье значение — критерии проверок («AC истории N»)."""
        error: str | None = None
        try:
            own = [d for d in load_checks(Path(root)) if d.scope == "story"]
        except CheckConfigError as err:
            own, error = [], str(err)
        criteria = _raw_criteria(root)
        try:
            acc, acc_criteria = await _load_acceptance(
                root, story_code, story_branch, list(children)
            )
            criteria.update(acc_criteria)
        except CheckConfigError as err:
            acc, error = [], str(err)
        seen: set[str] = set()
        defs = []
        for d in own + acc:
            if d.id not in seen:
                seen.add(d.id)
                defs.append(d)
        return defs, error, criteria

    async def _story_children(self, session, story_id) -> list[tuple[str, str]]:
        rows = (
            await session.execute(
                sa.select(Task.code, Task.description_md).where(Task.story_id == story_id)
            )
        ).all()
        return [(code, desc or "") for code, desc in rows]

    # --- точка вливания ----------------------------------------------------

    async def _story_pack_gate(self, session, story, task, refs) -> PackBatch | None:
        """Пачка предварительного слияния для текущих вершин или отложить вливание.
        None — у истории нет пакета приёмки (вливание как раньше)."""
        root = str(refs.root)
        defs, error, _crit = await self._story_pack_defs(
            root, story.code, refs.story_branch, await self._story_children(session, story.id)
        )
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
                defs, error, criteria = await self._story_pack_defs(
                    root, story.code, story_branch, await self._story_children(session, story.id)
                )
                baseline = await latest_batch(
                    session, story.id, label=STORY_BRANCH_LABEL, skip_pending=True
                )
                guarded, idle = guarded_checks(defs, baseline)
                wt = pack_worktree_path(root, story.code, "pre")
                ok, reason = await premerge_worktree(
                    root, wt, heads["story_head"], heads["task_head"]
                )
                try:
                    outcomes = (
                        await self._exec_pack(session, story, root, wt, guarded, error)
                        if ok
                        else [_unknown("premerge", "Предварительное слияние", reason)]
                    )
                finally:
                    await drop_worktree(root, wt)
                if idle and ok:
                    outcomes.append(scope_row(guarded, idle))
                label = premerge_label(heads["task"])
                batch_id = self._record_pack(
                    session, story, outcomes, label, {"premerge": heads}, defs, criteria
                )
                await session.flush()
                batch = await latest_batch(session, story.id, label=label)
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
                if idle and ok:
                    note += (
                        f"; не запускались до вливания (ещё красные на ветке истории): "
                        f"{', '.join(d.title for d in idle[:8])} — их проверит пакет ветки истории"
                    )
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
                defs, error, criteria = await self._story_pack_defs(
                    root, story.code, story_branch, await self._story_children(session, story.id)
                )
                retry = await self._retry_scope(session, story)
                wt = pack_worktree_path(root, story.code, "branch")
                ok, reason = await detached_worktree(root, wt, head)
                try:
                    outcomes = (
                        await self._exec_pack(session, story, root, wt, defs, error, retry)
                        if ok
                        else [_unknown("story-branch", "Снимок ветки истории", reason)]
                    )
                finally:
                    await drop_worktree(root, wt)
                if not outcomes:
                    outcomes = [_unknown("story-pack", "Пакет приёмки истории", "проверок нет")]
                batch_id = self._record_pack(
                    session, story, outcomes, STORY_BRANCH_LABEL, {"head": head}, defs, criteria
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
        self,
        session,
        story,
        root: str,
        cwd: Path,
        defs: list[CheckDef],
        error: str | None,
        retry: set[str] | None = None,
    ) -> list[CheckOutcome]:
        """Стенд истории по паспорту и проверки (run_pack_checks); явный провал
        повторяется один раз (нестабильные браузерные проверки, раздел 7 СТ) —
        у проверок из retry, None — у всех."""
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
        up = await bring_up(passport, root, story.code, src=cwd)  # {cwd} — слитый код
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
        parallel = await self._pack_parallel(session)
        vctx = await self._pack_kind_context(session, story, root, up.values)
        # проверки и дизайн-ревью идут дольше 5 минут: открытую транзакцию сервер
        # рвёт (idle_in_transaction_session_timeout, database.py) — пачка терялась
        await session.commit()

        async def run_one(d: CheckDef) -> CheckOutcome:
            cmd = d.cmd
            for key in ("web", "api", "code"):
                cmd = cmd.replace("{" + key + "}", up.values.get(key, ""))
            prepared = dataclasses.replace(d, cmd=cmd, env={**d.env, **env})
            repeat = retry is None or d.id[:32] in retry
            if d.kind == "visual" and not repeat:
                prepared = dataclasses.replace(prepared, spec={**d.spec, "retry_failed": False})
            timeout = d.timeout_sec if d.timeout_sec != 600 else default_timeout
            result = await self._pack_check(prepared, cwd, timeout, vctx)
            if repeat and not result.passed and not result.unknowns:
                again = await self._pack_check(prepared, cwd, timeout, vctx)
                if again.passed and not again.unknowns:
                    result = again
            return result

        # дизайн-ревью — после пачки, по свежим визуальным сверкам
        todo = [d for d in defs if d.kind != "design_review"]
        out += await run_pack_checks(todo, run_one, parallel)
        from daemon.config import load_daemon_settings
        from daemon.scheduler.design_review import run_design_reviews

        cfg = await load_daemon_settings(session)
        await session.commit()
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
        return await run_check(defn, cwd, timeout, att_refs=vctx.att_refs, kind_ctx=vctx)

    def _record_pack(
        self, session, story, outcomes, label: str, meta: dict, defs, criteria=None
    ) -> uuid.UUID:
        batch, at = uuid.uuid4(), _now()
        crit = {d.id: getattr(d, "criterion", None) or (criteria or {}).get(d.id) for d in defs}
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

    async def _story_branch_location(self, session, story) -> tuple[str, str, str] | None:
        """(корень репозитория, ветка истории, её вершина) или None."""
        from infrastructure.paths import host_to_container, task_repo_root
        from usecase.task.git_refs import stored_branch

        project = await session.get(Project, story.project_id)
        branch = await stored_branch(session, story.id)
        if not project or not project.path or not branch:
            return None
        root = host_to_container(task_repo_root(project.path, story.repo_path))
        try:
            head = await _git(["rev-parse", f"refs/heads/{branch}"], cwd=Path(root))
        except GitError:
            return None
        return root, branch, head

    async def _pack_parallel(self, session) -> int:
        raw = (
            await session.execute(
                sa.text("SELECT value FROM app_setting WHERE key = 'story_pack.parallel'")
            )
        ).scalar_one_or_none()
        try:
            return max(1, int(raw)) if raw not in (None, "") else 2
        except ValueError:
            return 2

    async def _retry_scope(self, session, story) -> set[str] | None:
        """Повтор красной проверки — только там, где красное что-то решает: была
        зелёной на ветке истории (регрессия) или открытых детей не осталось
        (финальный пакет перед ПСИ). None — повтор у всех."""
        from domain.mirroring.predicates import CHILD_CLOSED

        baseline = await latest_batch(
            session, story.id, label=STORY_BRANCH_LABEL, skip_pending=True
        )
        if baseline is None:
            return None
        open_children = (
            await session.execute(
                sa.select(sa.func.count()).where(
                    Task.story_id == story.id, Task.status_key.notin_(tuple(CHILD_CLOSED))
                )
            )
        ).scalar_one()
        if not open_children:
            return None
        return {check for check, row in baseline.by_check().items() if row.green}

    async def _retry_minutes(self, session) -> float:
        raw = (
            await session.execute(
                sa.text("SELECT value FROM app_setting WHERE key = 'story_pack.retry_minutes'")
            )
        ).scalar_one_or_none()
        try:
            return max(0.0, float(raw)) if raw not in (None, "") else 30.0
        except ValueError:
            return 30.0

    async def _maybe_rerun_story_pack(self, session, story, batch: PackBatch, jobs) -> bool:
        """Пачка ветки истории перезапускается, если она устарела: вершина ветки
        истории сменилась (догон базы вливаний не делает) или в ней нет явных
        провалов — одни неизвестности (стенд не поднялся, таймаут), а вливаний
        больше не будет. Не чаще раза в story_pack.retry_minutes (30 мин)."""
        import datetime as dt

        running = jobs.get(f"{story.code}:branch")
        if running is not None and not running.done():
            return False
        loc = await self._story_branch_location(session, story)
        if loc is None:
            return False
        root, branch, head = loc
        moved = head != batch.meta.get("head")
        if batch.green and moved:
            self._mark_story_branch_pending(session, story, head)  # гейт ждёт новую пачку
            await session.commit()
        elif batch.green or (any(r.red for r in batch.rows) and not moved):
            return False
        else:
            age = dt.datetime.now(dt.timezone.utc) - batch.created_at
            if age < dt.timedelta(minutes=await self._retry_minutes(session)):
                return False
        self._schedule_story_branch_pack(story, root, branch, head)
        return True

    async def _tick_story_pack(self, session) -> int:
        """Брошенная пачка «исполняется» (перезапуск демона) и устаревшая пачка
        ветки истории — перезапуск; красная пачка при закрытых детях — запись
        и уведомление (повтор записи — только при новом перечне провалов)."""
        from domain.mirroring.predicates import CHILD_CLOSED
        from usecase.journal.notifications import raise_event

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
                loc = await self._story_branch_location(session, story)
                if loc is None:
                    continue
                self._schedule_story_branch_pack(story, *loc)
                acted += 1
                continue
            batch = await latest_batch(session, story_id, label=STORY_BRANCH_LABEL)
            if batch is None:
                continue
            if await self._maybe_rerun_story_pack(session, story, batch, jobs):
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
            ref = batch_ref(batch.batch_id)
            failed = ", ".join(failed_titles(batch))
            last = (
                await session.execute(
                    sa.text(
                        "SELECT message FROM chronicle WHERE task_id = :t "
                        "AND rule_code = 'STORY_PACK' AND message LIKE 'Переход к ПСИ закрыт%' "
                        "ORDER BY created_at DESC LIMIT 1"
                    ),
                    {"t": str(story_id)},
                )
            ).scalar_one_or_none()
            if last and (ref in last or last.endswith(f"не пройдены: {failed}. {_NEED_WORK}")):
                continue
            message = (
                f"Переход к ПСИ закрыт: все дочерние закрыты, но пакет приёмки истории "
                f"красный ({ref}) — не пройдены: {failed}. {_NEED_WORK}"
            )
            session.add(_chronicle(story_id, "STORY_PACK", message[:1500]))
            await raise_event(session, story.code, "story_pack_red", message[:500])
            await session.commit()
            acted += 1
        return acted
