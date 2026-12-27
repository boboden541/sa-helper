"""СТ FNR-22 4.2.4 сквозь демон: пачка ребёнка истории получает проверки его
критериев из ветки истории; задача приёмки — проверку покрытия; вливание с
правкой каталога приёмки возвращает задачу с перечнем; заведение и изменение
проверок пишутся в хронику истории; назначение и конфиг охраны путей."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import sqlalchemy as sa
from repository.models import Chronicle, Project, Task, TaskBranch, TaskCheck, User

from daemon.runner import agent_runner as ar
from daemon.scheduler.scheduler import Daemon
from tests.daemon.test_fnr22_acceptance import STORY_MD, _commit_all, _decl, _git
from tests.daemon.test_heartbeat_retry import _maker, _ready_task
from tests.daemon.test_stale_and_merge import _run_row


async def _story_setup(_test_db, tmp_path: Path, status: str, acceptance_child=False):
    """Задача-ребёнок истории (status) + история + репозиторий: ветка истории с
    проверками приёмки, ветка ребёнка task/<код> с ослабленным сценарием."""
    agent_id, code = await _ready_task(_test_db, status=status)
    prefix = code.split("-")[0]
    story_code = f"{prefix}-981"
    story_branch = f"story/{story_code}"
    acc = f".harness/acceptance/{story_code}"
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.email", "t@t")
    _git(root, "config", "user.name", "t")
    (root / ".gitignore").write_text(".harness/*\n!.harness/acceptance/\n", encoding="utf-8")
    (root / "app.txt").write_text("app\n", encoding="utf-8")
    _commit_all(root, "base")
    _git(root, "checkout", "-qb", story_branch)
    if not acceptance_child:
        (root / acc).mkdir(parents=True)
        decl = json.dumps(_decl()).replace("AH-1", story_code)
        (root / acc / "checks.json").write_text(decl, encoding="utf-8")
        (root / acc / "board.sh").write_text("echo строгая; exit 1\n", encoding="utf-8")
        (root / acc / "card.sh").write_text("exit 0\n", encoding="utf-8")
        _commit_all(root, "проверки приёмки")
    _git(root, "checkout", "-qb", f"task/{code}")
    (root / acc).mkdir(parents=True, exist_ok=True)
    (root / acc / "board.sh").write_text("exit 0\n", encoding="utf-8")
    if acceptance_child:
        weak = _decl(manual_reason="")
        (root / acc / "checks.json").write_text(json.dumps(weak), encoding="utf-8")
    _commit_all(root, "правка каталога приёмки в ветке задачи")
    _git(root, "checkout", "-q", "main")
    maker = _maker(_test_db)
    async with maker() as s:
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        (await s.get(Project, task.project_id)).path = str(root)
        await s.execute(
            sa.text(
                "INSERT INTO task (id, project_id, code, task_type_id, title, description_md, "
                "status_key, flow_version_id, priority, author_id) "
                "SELECT gen_random_uuid(), t.project_id, :nc, tt.id, 'История', :md, "
                "'in_progress', fv.id, 'medium', t.author_id FROM task t, task_type tt, "
                "flow_version fv WHERE t.code = :c AND tt.key = 'story' "
                "AND fv.task_type_id = tt.id AND fv.is_current LIMIT 1"
            ),
            {"nc": story_code, "c": code, "md": STORY_MD},
        )
        story = (await s.execute(sa.select(Task).where(Task.code == story_code))).scalar_one()
        task.story_id = story.id
        task.description_md = "Экран доски. Закрывает AC истории 1."
        s.add(TaskBranch(task_id=story.id, branch_name=story_branch, worktree_path=str(root)))
        if acceptance_child:
            await _tag(s, task, "acceptance")
        await s.commit()
    return maker, agent_id, code, story_code, story_branch, root


async def _tag(s, task, label: str) -> None:
    tag_id = (
        await s.execute(
            sa.text(
                "INSERT INTO tag (id, label, is_author) VALUES (gen_random_uuid(), :l, false) "
                "ON CONFLICT (label) DO UPDATE SET label = EXCLUDED.label RETURNING id"
            ),
            {"l": label},
        )
    ).scalar_one()
    await s.execute(
        sa.text("INSERT INTO task_tag (task_id, tag_id) VALUES (:t, :g)"),
        {"t": str(task.id), "g": str(tag_id)},
    )


async def test_child_batch_gets_story_version_of_its_checks(_test_db, tmp_path):
    """AC-4.2.4.3 сквозь _after_run: ослабленный в ветке ребёнка сценарий
    исполняется в версии ветки истории — в пачке красная проверка приёмки."""
    maker, agent_id, code, story_code, _sb, root = await _story_setup(
        _test_db, tmp_path, "in_testing"
    )
    child_wt = tmp_path / "child-wt"
    _git(root, "worktree", "add", "-q", str(child_wt), f"task/{code}")
    daemon = Daemon(maker, runner=None)
    async with maker() as s:
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        run = await _run_row(s, task, agent_id, "in_testing")
        agent = await s.get(User, agent_id)
    report = ar.RunReport(status="success", summary_md="проверено")
    await daemon._after_run(task, agent, report, run.id, str(child_wt), "in_testing", {})
    async with maker() as s:
        rows = (
            (await s.execute(sa.select(TaskCheck).where(TaskCheck.task_id == task.id)))
            .scalars()
            .all()
        )
    by_id = {r.check: r for r in rows}
    # проверка критерия ребёнка; acc-card закреплена за другой задачей — не его
    assert set(by_id) == {"acc-board"}
    assert not by_id["acc-board"].passed and "строгая" in (by_id["acc-board"].detail or "")


async def test_acceptance_task_gets_coverage_check_not_own_verdict(_test_db, tmp_path):
    """AC-4.2.4.4: задача приёмки получает программную проверку покрытия
    критериев истории; свои сценарии демоном не судит."""
    from daemon.scheduler.acceptance_checks import story_acceptance_outcomes

    maker, _agent, code, story_code, _sb, root = await _story_setup(
        _test_db, tmp_path, "in_progress", acceptance_child=True
    )
    wt = tmp_path / "acc-wt"
    _git(root, "worktree", "add", "-q", str(wt), f"task/{code}")
    (wt / f".harness/acceptance/{story_code}").mkdir(parents=True, exist_ok=True)
    async with maker() as s:
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
    out = await story_acceptance_outcomes(maker, task, str(wt), "in_progress", "work", True, {})
    assert [o.check for o in out] == ["acc-coverage"]
    assert not out[0].passed and "без обоснования" in out[0].detail
    forced = await story_acceptance_outcomes(
        maker, task, str(wt), "in_progress", "work", True, {}, force=True
    )
    assert forced[0].check == "acc-coverage" and len(forced) > 1  # harness_check — и сценарии


async def test_frozen_merge_returns_task_with_note_and_context(_test_db, tmp_path):
    """AC-4.2.4.3: вливание ребёнка, меняющего каталог приёмки, отклонено —
    задача в «В работе», перечень в хронике задачи и истории и в контексте."""
    from infrastructure.git.worktree import ensure_task_worktree
    from usecase.journal.checklists import put_checklist
    from usecase.task.context_bundle import build_context_md

    maker, agent_id, code, story_code, story_branch, root = await _story_setup(
        _test_db, tmp_path, "in_testing"
    )
    daemon = Daemon(maker, runner=None)
    async with maker() as s:
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        human = (await s.execute(sa.select(User).where(User.name == "Алексей"))).scalar_one()
        await put_checklist(s, human, task, "developer", "# План\nx реализовано")
        await s.execute(
            sa.text(
                "UPDATE flow_transition SET cond_checklist = false WHERE flow_version_id = :fv "
                "AND from_status = 'in_testing' AND to_status = 'done'"
            ),
            {"fv": str(task.flow_version_id)},
        )
        await s.commit()
        from domain.transition.graph import invalidate_cache

        invalidate_cache()
        await ensure_task_worktree(str(root), story_code, "main", branch=story_branch)
        run = await _run_row(s, task, agent_id, "in_testing")
        agent = await s.get(User, agent_id)
        report = ar.RunReport(
            status="success",
            summary_md="тесты зелёные",
            artifact_md="# qa_report\nok",
            artifact_kind="qa_report",
            proposed_transition={"to": "done", "reason": "приёмка пройдена"},
        )
        assert await daemon._apply_report_txn(s, task, agent, report, {}, str(run.id)) is True
    async with maker() as s:
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        assert task.status_key == "in_progress"
        own = (
            (
                await s.execute(
                    sa.select(Chronicle.message).where(
                        Chronicle.task_id == task.id, Chronicle.rule_code == "MERGE_GUARD"
                    )
                )
            )
            .scalars()
            .all()
        )
        assert own and own[0].startswith("Вливание остановлено:")
        assert f".harness/acceptance/{story_code}/board.sh" in own[0]
        story_note = (
            (
                await s.execute(
                    sa.select(Chronicle.message).where(
                        Chronicle.task_id == task.story_id, Chronicle.rule_code == "MERGE_GUARD"
                    )
                )
            )
            .scalars()
            .all()
        )
        assert story_note and story_note[0].startswith(f"{code}: Вливание остановлено:")
        ctx = await build_context_md(s, task)
        assert "Остановленное вливание" in ctx and "проверки приёмки" in ctx
    tip = _git(root, "rev-parse", story_branch).strip()
    assert _git(root, "log", "--oneline", "-1", tip).find(f"task/{code}") < 0


async def test_acceptance_task_merge_writes_story_chronicle(_test_db, tmp_path):
    """4.2.4 п.4: проверки меняет только задача приёмки — её вливание не
    отклоняется, заведение и изменение проверок пишутся в хронику истории."""
    from infrastructure.git.merge_guard import MergeGuardConfig
    from infrastructure.git.worktree import ensure_task_worktree, merge_into_branch

    from daemon.scheduler.acceptance_merge import acceptance_freeze, note_acceptance_merge

    maker, _agent, code, story_code, story_branch, root = await _story_setup(
        _test_db, tmp_path, "in_testing", acceptance_child=True
    )
    await ensure_task_worktree(str(root), story_code, "main", branch=story_branch)
    async with maker() as s:
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        story = await s.get(Task, task.story_id)
        guard = await acceptance_freeze(s, task, MergeGuardConfig())
        assert guard.frozen_paths == ()  # задача приёмки — не заморожена
        info = await merge_into_branch(str(root), code, story_branch, story_code, guard=guard)
        await note_acceptance_merge(s, task, story, str(root), info["merge_commit"])
        await s.commit()
    acc = f".harness/acceptance/{story_code}"
    _git(root, "checkout", "-q", f"task/{code}")
    (root / acc / "board.sh").write_text("echo v2; exit 1\n", encoding="utf-8")
    _commit_all(root, "возврат: уточнил сценарий")
    _git(root, "checkout", "-q", "main")
    async with maker() as s:
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        story = await s.get(Task, task.story_id)
        info = await merge_into_branch(str(root), code, story_branch, story_code, guard=guard)
        await note_acceptance_merge(s, task, story, str(root), info["merge_commit"])
        await s.commit()
        notes = (
            (
                await s.execute(
                    sa.select(Chronicle.message)
                    .where(Chronicle.task_id == story.id, Chronicle.rule_code == "ACCEPTANCE")
                    .order_by(Chronicle.created_at)
                )
            )
            .scalars()
            .all()
        )
    assert notes[0].startswith(f"Проверки приёмки истории заведены задачей {code}")
    assert notes[1].startswith(f"Проверки приёмки изменены возвратом задачи {code}")
    assert f"{acc}/board.sh" in notes[1]


async def test_routing_and_path_guard_config_from_db(_test_db, tmp_path):
    from daemon.scheduler.acceptance_checks import run_path_guard
    from daemon.scheduler.acceptance_routing import acceptance_routing

    maker, _agent, code, story_code, _sb, _root = await _story_setup(
        _test_db, tmp_path, "in_progress", acceptance_child=True
    )
    async with maker() as s:
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        prep = (
            await s.execute(sa.select(User.id).where(User.name == "Подготовщик приёмки"))
        ).scalar_one()
        agents, tasks = await acceptance_routing(s, [task.id])
        assert str(prep) in agents and str(task.id) in tasks
        cfg = await run_path_guard(s, task)
        assert cfg == {
            "task": code,
            "story": story_code,
            "acceptance_owner": True,
            "story_branch": f"story/{story_code}",
        }
        story = await s.get(Task, task.story_id)
        assert (await run_path_guard(s, story))["acceptance_owner"] is False


async def test_live_db_script_is_idempotent(_test_db, tmp_path):
    """Скрипт выкатки: подготовщик рядом с разработчиком на «В работе»; повтор — без изменений."""
    await _ready_task(_test_db, status="in_progress")
    script = (
        Path(__file__).resolve().parents[2] / "scripts" / "fnr22" / "acceptance_profile.sql"
    ).read_text(encoding="utf-8")
    query = (
        "SELECT count(*) FROM assignment a JOIN task_type t ON t.id = a.task_type_id "
        'JOIN "user" u ON u.id = a.user_id '
        "WHERE t.key = 'common_task' AND a.status_key = 'in_progress' "
        "AND u.name = 'Подготовщик приёмки'"
    )
    for _ in range(2):
        async with _test_db.connect() as conn:
            raw = await conn.get_raw_connection()
            await raw.driver_connection.execute(script)
        async with _maker(_test_db)() as s:
            assert (await s.execute(sa.text(query))).scalar_one() == 1
            skills = (
                await s.execute(
                    sa.text(
                        'SELECT p.skills FROM agent_profile p JOIN "user" u ON u.id = p.user_id '
                        "WHERE u.name = 'Подготовщик приёмки'"
                    )
                )
            ).scalar_one()
            assert skills == ["acceptance-preparation"]


def test_subprocess_isolation_marker():
    # тесты выше создают репозитории: окружение git — своё (conftest чистит GIT_*)
    assert "GIT_DIR" not in subprocess.os.environ


async def test_acceptance_freeze_narrowed_to_own_story_and_base_for_sync(_test_db, tmp_path):
    """Заморожен только каталог своей истории; у задачи догона базы пути,
    совпадающие с базой, правкой не считаются (иначе каталог другой истории
    или самой истории, пришедший из main, навсегда остановил бы догон)."""
    from infrastructure.git.frozen_paths import find_frozen_changes
    from infrastructure.git.merge_guard import MergeGuardConfig

    from daemon.scheduler.acceptance_merge import acceptance_freeze

    maker, _agent, code, story_code, story_branch, root = await _story_setup(
        _test_db, tmp_path, "in_progress"
    )
    async with maker() as s:
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        guard = await acceptance_freeze(s, task, MergeGuardConfig(), base="main")
        assert guard.frozen_paths == (f".harness/acceptance/{story_code}/",)
        assert guard.frozen_same_as is None  # обычный ребёнок
        await _tag(s, task, "base-sync")
        await s.commit()
        sync_guard = await acceptance_freeze(s, task, MergeGuardConfig(), base="main")
        assert sync_guard.frozen_same_as == "main"
    # в main появились каталоги приёмки: своей истории и другой
    own = f".harness/acceptance/{story_code}/from-main.sh"
    other = ".harness/acceptance/ZZ-7/x.sh"
    for rel in (own, other):
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text("exit 0\n", encoding="utf-8")
    _commit_all(root, "main: каталоги приёмки")
    _git(root, "checkout", "-qb", "task/SYNC", story_branch)
    _git(root, "merge", "-q", "--no-ff", "-m", "догон main", "main")
    _git(root, "checkout", "-q", "main")
    frozen = guard.frozen_paths
    assert await find_frozen_changes(root, "task/SYNC", story_branch, frozen) == [own]
    assert await find_frozen_changes(root, "task/SYNC", story_branch, frozen, "main") == []


async def test_stopped_merge_return_commands_pass_guard_and_remerge(_test_db, tmp_path):
    """Возврат «меняет проверки приёмки» выполним: git checkout <ветка истории>
    -- <путь> и git rm добавленного проходят охрану, следующее вливание проходит;
    удалить файл, который есть в ветке истории, охрана не даёт."""
    from infrastructure.git.frozen_paths import FrozenPathChange
    from infrastructure.git.merge_guard import MergeGuardConfig
    from infrastructure.git.worktree import ensure_task_worktree, merge_into_branch

    from daemon.runner.path_guard import command_denial_reason
    from daemon.scheduler.acceptance_checks import run_path_guard
    from daemon.scheduler.acceptance_merge import acceptance_freeze

    maker, _agent, code, story_code, story_branch, root = await _story_setup(
        _test_db, tmp_path, "in_testing"
    )
    acc = f".harness/acceptance/{story_code}"
    _git(root, "checkout", "-q", f"task/{code}")
    (root / acc / "extra.sh").write_text("exit 0\n", encoding="utf-8")
    _commit_all(root, "добавил свою проверку")
    _git(root, "checkout", "-q", "main")
    await ensure_task_worktree(str(root), story_code, "main", branch=story_branch)
    async with maker() as s:
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        guard = await acceptance_freeze(s, task, MergeGuardConfig(), base="main")
        cfg = await run_path_guard(s, task)
    try:
        await merge_into_branch(str(root), code, story_branch, story_code, guard=guard)
        raise AssertionError("вливание должно быть остановлено")
    except FrozenPathChange as stop:
        assert stop.files == [f"{acc}/board.sh", f"{acc}/extra.sh"]
        assert f"git checkout {story_branch} -- <путь>" in stop.note and "git rm" in stop.note
    wt = tmp_path / "child-wt"
    _git(root, "worktree", "add", "-q", str(wt), f"task/{code}")
    allowed = [
        f"git checkout {story_branch} -- {acc}/board.sh",
        f"git restore --source={story_branch} --staged --worktree {acc}/board.sh",
        f"git rm -q {acc}/extra.sh",
    ]
    for cmd in allowed:
        assert command_denial_reason(cmd, str(wt), cfg) == "", cmd
    assert command_denial_reason(f"git rm -q {acc}/card.sh", str(wt), cfg)  # есть в истории
    assert command_denial_reason(f"git checkout task/{code} -- {acc}/board.sh", str(wt), cfg)
    _git(wt, "checkout", story_branch, "--", f"{acc}/board.sh")
    _git(wt, "rm", "-q", f"{acc}/extra.sh")
    _git(wt, "commit", "-qm", "вернул проверки приёмки к версии истории")
    info = await merge_into_branch(str(root), code, story_branch, story_code, guard=guard)
    assert info["merge_commit"]
