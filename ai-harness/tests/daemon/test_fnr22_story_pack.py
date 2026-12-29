"""FNR-22 4.2.5 — пакет приёмки истории силами демона; 4.1.2 п. 7.

Перед вливанием ребёнка демон строит предварительное слияние и исполняет
проверки области story; регрессия зелёной проверки останавливает вливание,
красная «ожидаемая» — нет; после вливания пакет исполняется на ветке истории.
Удаление работы соседа допускается, если его проверки зелёные."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
import sqlalchemy as sa
from repository.models import Chronicle, Project, Task
from usecase.story.story_pack import STORY_BRANCH_LABEL, latest_batch, story_pack_state

from tests.daemon.test_heartbeat_retry import _maker, _ready_task


def _git(cwd: Path, *args: str) -> str:
    res = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    assert res.returncode == 0, (args, res.stderr)
    return res.stdout.strip()


def _commit(cwd: Path, msg: str) -> None:
    _git(cwd, "add", "-A")
    _git(cwd, "commit", "-qm", msg)


CHECKS = [
    {
        "id": "feat",
        "title": "Функция соседа",
        "cmd": "grep -q keep settings.ts",
        "scope": "story",
        "criterion": "AC истории 1",
    },
    {"id": "base", "title": "База", "cmd": "test -f base.txt", "scope": "story"},
    {"id": "later", "title": "Пока не сделано", "cmd": "test -f later.txt", "scope": "story"},
]


def _repo(tmp_path: Path, story_branch: str, sibling: str, own: str) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.email", "t@t")
    _git(root, "config", "user.name", "t")
    (root / "base.txt").write_text("база\n", encoding="utf-8")
    (root / ".harness").mkdir()
    (root / ".harness" / "checks.json").write_text(json.dumps({"checks": CHECKS}), "utf-8")
    (root / ".harness" / "passport.json").write_text(
        json.dumps({"start": "true", "stop": "true", "health": "", "urls": {"web": "http://w"}}),
        encoding="utf-8",
    )
    _commit(root, "base")
    _git(root, "branch", story_branch)
    _git(root, "checkout", "-qb", f"task/{sibling}", story_branch)
    (root / "settings.ts").write_text(
        "keep-1\n" + "".join(f"настройки {i}\n" for i in range(30)), encoding="utf-8"
    )
    _commit(root, "sibling: настройки")
    _git(root, "checkout", "-q", story_branch)
    _git(
        root,
        "merge",
        "--no-ff",
        "-qm",
        f"Merge task/{sibling} into {story_branch}",
        f"task/{sibling}",
    )
    _git(root, "checkout", "-qb", f"task/{own}", story_branch)
    _git(root, "checkout", "-q", "main")
    return root


async def _setup(_test_db, tmp_path, sibling_desc="Реализует AC истории 1"):
    from infrastructure.git.worktree import ensure_task_worktree
    from repository.models import TaskArtifact, User
    from usecase.journal.checklists import put_checklist

    from daemon.scheduler.scheduler import Daemon

    agent_id, code = await _ready_task(_test_db, status="in_testing")
    prefix = code.split("-")[0]
    story_code, sib_code = f"{prefix}-971", f"{prefix}-972"
    story_branch = f"story/{story_code}"
    root = _repo(tmp_path, story_branch, sib_code, code)
    maker = _maker(_test_db)
    async with maker() as s:
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        project = await s.get(Project, task.project_id)
        old_path, project.path = project.path, str(root)
        for new_code, type_key, status, desc in (
            (story_code, "story", "in_progress", ""),
            (sib_code, "common_task", "done", sibling_desc),
        ):
            await s.execute(
                sa.text(
                    "INSERT INTO task (id, project_id, code, task_type_id, title, description_md, "
                    "status_key, flow_version_id, priority, author_id) "
                    "SELECT gen_random_uuid(), t.project_id, :nc, tt.id, 'Т', :d, :st, "
                    "fv.id, 'medium', t.author_id FROM task t, task_type tt, flow_version fv "
                    "WHERE t.code = :c AND tt.key = :tk AND fv.task_type_id = tt.id "
                    "AND fv.is_current LIMIT 1"
                ),
                {"nc": new_code, "c": code, "tk": type_key, "st": status, "d": desc},
            )
        story = (await s.execute(sa.select(Task).where(Task.code == story_code))).scalar_one()
        sibling = (await s.execute(sa.select(Task).where(Task.code == sib_code))).scalar_one()
        task.story_id = story.id
        sibling.story_id = story.id
        human = (await s.execute(sa.select(User).where(User.name == "Алексей"))).scalar_one()
        await put_checklist(s, human, task, "developer", "# План\nx реализовано")
        # VERIFIED-отчёт тестировщика уже принят — вливание идёт после него
        s.add(TaskArtifact(task_id=task.id, kind="qa_report", body_md="ok", created_by=human.id))
        await s.commit()
    await ensure_task_worktree(str(root), story_code, "main", branch=story_branch)
    daemon = Daemon(maker, runner=None)
    return daemon, maker, root, code, story_code, story_branch, agent_id, old_path


async def _restore(maker, code, old_path):
    async with maker() as s:
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        project = await s.get(Project, task.project_id)
        project.path = old_path
        await s.commit()


async def _baseline(daemon, maker, root, story_code, story_branch):
    async with maker() as s:
        story = (await s.execute(sa.select(Task).where(Task.code == story_code))).scalar_one()
        head = _git(root, "rev-parse", story_branch)
        await daemon._story_branch_job(story.project_id, story.id, str(root), story_branch, head)
        batch = await latest_batch(s, story.id, label=STORY_BRANCH_LABEL)
        return {r.check: r.green for r in batch.rows}


async def _wait_jobs(daemon):
    for job in list(daemon._pack_state()[0].values()):
        await job


async def _merge(daemon, maker, code):
    async with maker() as s:
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        await daemon._merge_before_done(s, task)


async def _chronicles(maker, code, rule) -> list[str]:
    async with maker() as s:
        tid = (await s.execute(sa.select(Task.id).where(Task.code == code))).scalar_one()
        return list(
            (
                await s.execute(
                    sa.select(Chronicle.message)
                    .where(Chronicle.task_id == tid, Chronicle.rule_code == rule)
                    .order_by(Chronicle.created_at)
                )
            ).scalars()
        )


async def test_regression_on_premerge_stops_merge_and_returns_task(_test_db, tmp_path):
    """AC-4.2.5.1: вливание ребёнка, ломающее зелёную проверку соседа на
    предварительном слиянии, отклонено; ребёнок возвращён в работу с перечнем."""
    from usecase.task.context_bundle import build_context_md
    from usecase.task.merge_guard_note import stopped_merge_message

    from daemon.scheduler.story_pack import StoryPackPending

    daemon, maker, root, code, story_code, story_branch, _agent, old = await _setup(
        _test_db, tmp_path
    )
    try:
        assert await _baseline(daemon, maker, root, story_code, story_branch) == {
            "feat": True,
            "base": True,
            "later": False,
        }
        _git(root, "checkout", "-q", f"task/{code}")
        (root / "settings.ts").write_text("переписано\n", encoding="utf-8")
        _commit(root, "Доска: definite-размещение")
        _git(root, "checkout", "-q", "main")
        tip = _git(root, "rev-parse", story_branch)
        async with maker() as s:
            task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
            task.merge_pending_since = sa.func.now()
            await s.commit()
        async with maker() as s:
            with pytest.raises(StoryPackPending):
                task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
                await daemon._merge_before_done(s, task)
        await _wait_jobs(daemon)
        async with maker() as s:
            assert await daemon._tick_merge_queue(s) == 0
        async with maker() as s:
            task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
            assert task.status_key == "in_progress" and task.merge_pending_since is None
            message = await stopped_merge_message(s, task)
            assert message.startswith("Вливание остановлено: ломает проверки истории")
            assert "Функция соседа" in message and "check:" in message
            assert "Пока не сделано" not in message, "ожидаемая красная — не регрессия"
            assert "## Остановленное вливание" in await build_context_md(s, task)
        story_notes = await _chronicles(maker, story_code, "STORY_PACK")
        assert any("регрессия: Функция соседа" in n for n in story_notes)
        assert _git(root, "rev-parse", story_branch) == tip, "в историю ничего не влито"
    finally:
        await _restore(maker, code, old)


async def test_expected_red_does_not_stop_merge_and_story_branch_pack_runs(_test_db, tmp_path):
    """4.2.5 п. 3–4: новая красная проверка (ещё не реализована детьми) вливание не
    останавливает — «ожидается от детей»; после вливания — пачка ветки истории."""
    from daemon.scheduler.story_pack import StoryPackPending

    daemon, maker, root, code, story_code, story_branch, _agent, old = await _setup(
        _test_db, tmp_path
    )
    try:
        await _baseline(daemon, maker, root, story_code, story_branch)
        _git(root, "checkout", "-q", f"task/{code}")
        (root / "own.txt").write_text("своё\n", encoding="utf-8")
        _commit(root, "своя работа")
        _git(root, "checkout", "-q", "main")
        with pytest.raises(StoryPackPending):
            await _merge(daemon, maker, code)
        await _wait_jobs(daemon)
        await _merge(daemon, maker, code)
        async with maker() as s:
            story = (await s.execute(sa.select(Task).where(Task.code == story_code))).scalar_one()
            assert (await story_pack_state(s, story.id)).startswith("pending:")
        await _wait_jobs(daemon)
        async with maker() as s:
            state = await story_pack_state(s, story.id)
            assert state.startswith("red:"), "later всё ещё красная — гейт закрыт"
            batch = await latest_batch(s, story.id, label=STORY_BRANCH_LABEL)
            assert batch.meta["head"] == _git(root, "rev-parse", story_branch)
            assert {r.check for r in batch.rows} == {"feat", "base", "later"}
            assert (batch.rows[0].artifacts or {}).get("criterion") in (None, "AC истории 1")
            pre = await latest_batch(s, story.id, prefix="предварительное слияние")
            assert {r.check for r in pre.rows} == {"feat", "base", "pack-scope"}, (
                "перед вливанием — только зелёное на ветке истории"
            )
        notes = await _chronicles(maker, story_code, "STORY_PACK")
        assert any("не запускались до вливания" in n and "Пока не сделано" in n for n in notes)
        assert _git(root, "log", "-1", "--format=%s", story_branch).startswith("Merge")
    finally:
        await _restore(maker, code, old)


async def test_sibling_deletion_allowed_when_its_checks_stay_green(_test_db, tmp_path):
    """4.1.2 п. 7: задача переписывает файл соседа (удаляет его строки), но
    проверка соседа зелёная на предварительном слиянии — вливание допущено,
    факт с перечнем — в хронику истории."""
    from daemon.scheduler.story_pack import StoryPackPending

    daemon, maker, root, code, story_code, story_branch, _agent, old = await _setup(
        _test_db, tmp_path
    )
    try:
        await _baseline(daemon, maker, root, story_code, story_branch)
        _git(root, "checkout", "-q", f"task/{code}")
        (root / "settings.ts").write_text("keep-2 переписано по-новому\n", encoding="utf-8")
        _commit(root, "переделка настроек")
        _git(root, "checkout", "-q", "main")
        with pytest.raises(StoryPackPending):
            await _merge(daemon, maker, code)
        await _wait_jobs(daemon)
        await _merge(daemon, maker, code)
        notes = await _chronicles(maker, story_code, "MERGE_GUARD")
        assert notes and "допущено" in notes[-1] and "settings.ts" in notes[-1]
        await _wait_jobs(daemon)
    finally:
        await _restore(maker, code, old)


async def test_sibling_deletion_without_mapped_checks_still_stops(_test_db, tmp_path):
    from infrastructure.git.merge_guard import SiblingWorkLoss

    from daemon.scheduler.story_pack import StoryPackPending

    daemon, maker, root, code, story_code, story_branch, _agent, old = await _setup(
        _test_db, tmp_path, sibling_desc="без ссылок на критерии"
    )
    try:
        await _baseline(daemon, maker, root, story_code, story_branch)
        _git(root, "checkout", "-q", f"task/{code}")
        (root / "settings.ts").write_text("keep-2 переписано\n", encoding="utf-8")
        _commit(root, "переделка настроек")
        _git(root, "checkout", "-q", "main")
        with pytest.raises(StoryPackPending):
            await _merge(daemon, maker, code)
        await _wait_jobs(daemon)
        with pytest.raises(SiblingWorkLoss):
            await _merge(daemon, maker, code)
    finally:
        await _restore(maker, code, old)


async def test_tick_restarts_abandoned_pack_and_notes_red_gate_once(_test_db, tmp_path):
    """Пачка «исполняется» без задания (перезапуск демона) — тик перезапускает;
    красная пачка при закрытых детях — одна запись «Переход к ПСИ закрыт» и
    уведомление (отказ гейта называет упавшие проверки)."""
    daemon, maker, root, code, story_code, story_branch, _agent, old = await _setup(
        _test_db, tmp_path
    )
    try:
        async with maker() as s:
            story = (await s.execute(sa.select(Task).where(Task.code == story_code))).scalar_one()
            await s.execute(
                sa.text(
                    "INSERT INTO task_branch (id, task_id, branch_name, worktree_path) "
                    "VALUES (gen_random_uuid(), :t, :b, :p)"
                ),
                {"t": str(story.id), "b": story_branch, "p": str(root)},
            )
            daemon._mark_story_branch_pending(s, story, "deadbeef")
            await s.execute(sa.update(Task).where(Task.code == code).values(status_key="done"))
            await s.commit()
            assert await daemon._tick_story_pack(s) == 1
        await _wait_jobs(daemon)
        async with maker() as s:
            assert (await story_pack_state(s, story.id)).startswith("red:")
            assert await daemon._tick_story_pack(s) == 1
            assert await daemon._tick_story_pack(s) == 0, "запись — один раз на пачку"
            event = (
                await s.execute(
                    sa.text(
                        "SELECT message FROM notification WHERE code = :c "
                        "AND event_key = 'story_pack_red'"
                    ),
                    {"c": story_code},
                )
            ).scalar_one()
            assert "Пока не сделано" in event
        notes = await _chronicles(maker, story_code, "STORY_PACK")
        assert sum("Переход к ПСИ закрыт" in n for n in notes) == 1
    finally:
        await _restore(maker, code, old)


async def test_pack_takes_unbound_story_and_visual_acceptance_checks(_test_db, tmp_path):
    """В пакет истории идут проверки каталога приёмки области story, не
    привязанные к детям (поле tasks / «AC истории N» в постановке ребёнка) и
    визуальные сверки без явной области; критерий попадает в пачку."""
    daemon, maker, root, code, story_code, story_branch, _agent, old = await _setup(
        _test_db, tmp_path
    )
    try:
        swt = root / ".harness" / "worktrees" / story_code  # ветка истории — в её копии
        acc = swt / ".harness" / "acceptance" / story_code
        acc.mkdir(parents=True)
        (acc / "checks.json").write_text(
            json.dumps(
                {
                    "checks": [
                        {
                            "id": "lvl",
                            "title": "Уровень истории",
                            "cmd": "true",
                            "criterion": "AC истории 3",
                        },
                        {
                            "id": "kid",
                            "title": "Критерий ребёнка",
                            "cmd": "true",
                            "criterion": "AC истории 1",
                        },
                        {"id": "own", "title": "Задача ребёнка", "cmd": "true", "tasks": [code]},
                        {
                            "id": "st",
                            "title": "Явно история",
                            "cmd": "true",
                            "scope": "story",
                            "tasks": [code],
                        },
                        {
                            "id": "vis",
                            "title": "Вид",
                            "kind": "visual",
                            "reference": "{att:p}/index.html",
                            "criterion": "AC истории 1",
                        },
                    ]
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        _git(swt, "add", "-f", ".harness/acceptance")
        _git(swt, "commit", "-qm", "проверки приёмки")
        async with maker() as s:
            story = (await s.execute(sa.select(Task).where(Task.code == story_code))).scalar_one()
            children = await daemon._story_children(s, story.id)
        defs, error, criteria = await daemon._story_pack_defs(
            str(root), story_code, story_branch, children
        )
        ids = {d.id for d in defs}
        assert error is None
        assert {"acc-lvl", "acc-st", "acc-vis"} <= ids, ids
        assert "acc-kid" not in ids, "критерий ребёнка — в его ветке (сосед ссылается на AC 1)"
        assert "acc-own" not in ids, "проверка из tasks ребёнка — в его ветке"
        assert {"feat", "base", "later"} <= ids, "область story проекта — как раньше"
        assert criteria["acc-lvl"] == "AC истории 3" and criteria["feat"] == "AC истории 1"
    finally:
        await _restore(maker, code, old)


async def _story_with_branch_row(daemon, maker, root, code, story_code, story_branch):
    async with maker() as s:
        story = (await s.execute(sa.select(Task).where(Task.code == story_code))).scalar_one()
        await s.execute(
            sa.text(
                "INSERT INTO task_branch (id, task_id, branch_name, worktree_path) "
                "VALUES (gen_random_uuid(), :t, :b, :p) ON CONFLICT (task_id) DO NOTHING"
            ),
            {"t": str(story.id), "b": story_branch, "p": str(root)},
        )
        await s.execute(sa.update(Task).where(Task.code == code).values(status_key="done"))
        await s.commit()
        return story


async def _age_batches(maker, story_id, minutes: int) -> None:
    async with maker() as s:
        await s.execute(
            sa.text(
                "UPDATE task_check SET created_at = created_at - make_interval(mins => :m) "
                "WHERE task_id = :t"
            ),
            {"m": minutes, "t": str(story_id)},
        )
        await s.commit()


async def test_tick_reruns_unknown_only_or_moved_story_pack(_test_db, tmp_path):
    """Красная пачка ветки истории из одних неизвестностей перезапускается тиком,
    не чаще раза в story_pack.retry_minutes; явный провал на той же вершине — нет;
    сменилась вершина ветки истории — перезапуск (зелёная — сразу «исполняется»)."""
    daemon, maker, root, code, story_code, story_branch, _agent, old = await _setup(
        _test_db, tmp_path
    )
    passport = root / ".harness" / "passport.json"
    good = passport.read_text(encoding="utf-8")
    try:
        story = await _story_with_branch_row(daemon, maker, root, code, story_code, story_branch)
        passport.write_text(
            json.dumps({"start": "exit 1", "stop": "true", "health": "", "urls": {"web": "w"}}),
            encoding="utf-8",
        )
        head = _git(root, "rev-parse", story_branch)
        await daemon._story_branch_job(story.project_id, story.id, str(root), story_branch, head)
        async with maker() as s:
            batch = await latest_batch(s, story.id, label=STORY_BRANCH_LABEL)
            assert batch.rows and all(r.unknowns for r in batch.rows), "только неизвестности"
            assert await daemon._tick_story_pack(s) == 1, "запись об отказе гейта"
            assert await daemon._tick_story_pack(s) == 0, "свежая пачка — ждём интервал"
        passport.write_text(good, encoding="utf-8")
        await _age_batches(maker, story.id, 31)
        async with maker() as s:
            assert await daemon._tick_story_pack(s) == 1, "перезапуск после интервала"
        await _wait_jobs(daemon)
        async with maker() as s:
            batch = await latest_batch(s, story.id, label=STORY_BRANCH_LABEL)
            assert {r.check: r.green for r in batch.rows} == {
                "feat": True,
                "base": True,
                "later": False,
            }
            # явный провал на той же вершине: перезапуска нет, только запись (новый перечень)
            await daemon._tick_story_pack(s)
        await _age_batches(maker, story.id, 31)
        async with maker() as s:
            assert await daemon._tick_story_pack(s) == 0
        swt = root / ".harness" / "worktrees" / story_code
        (swt / "later.txt").write_text("готово\n", encoding="utf-8")
        _commit(swt, "догон базы принёс later")
        await _age_batches(maker, story.id, 31)
        async with maker() as s:
            assert await daemon._tick_story_pack(s) == 1, "вершина сменилась"
        await _wait_jobs(daemon)
        async with maker() as s:
            assert (await story_pack_state(s, story.id)).startswith("green:")
        (swt / "more.txt").write_text("ещё\n", encoding="utf-8")
        _commit(swt, "ещё догон")
        async with maker() as s:
            assert await daemon._tick_story_pack(s) == 1
            assert (await story_pack_state(s, story.id)).startswith("pending:"), (
                "зелёная пачка старой вершины гейт не открывает"
            )
        await _wait_jobs(daemon)
    finally:
        passport.write_text(good, encoding="utf-8")
        await _restore(maker, code, old)


async def test_pack_checks_run_without_open_transaction(_test_db, tmp_path, monkeypatch):
    """Проверки пакета идут дольше 5 минут: открытую транзакцию сервер рвёт
    (idle_in_transaction_session_timeout), и пачка терялась — «connection is
    closed» на чтении настроек после проверок (AH-384, 29.12.2026)."""
    from daemon.scheduler import story_pack as sp

    daemon, maker, root, _code, story_code, story_branch, _agent, old = await _setup(
        _test_db, tmp_path
    )
    seen: dict = {}
    states: list[bool] = []
    real_ctx, real_check = sp.StoryPackMixin._pack_kind_context, sp.StoryPackMixin._pack_check

    async def ctx(self, session, story, root_, values):
        seen["session"] = session
        return await real_ctx(self, session, story, root_, values)

    async def check(self, defn, cwd, timeout, vctx):
        states.append(seen["session"].in_transaction())
        return await real_check(self, defn, cwd, timeout, vctx)

    monkeypatch.setattr(sp.StoryPackMixin, "_pack_kind_context", ctx)
    monkeypatch.setattr(sp.StoryPackMixin, "_pack_check", check)
    try:
        await _baseline(daemon, maker, root, story_code, story_branch)
        assert states and not any(states), "проверки пакета — без открытой транзакции"
    finally:
        await _restore(maker, _code, old)
