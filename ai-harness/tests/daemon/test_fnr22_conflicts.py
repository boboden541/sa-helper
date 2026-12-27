"""FNR-22 волна 6 (4.6.1, 4.6.3, 4.6.6, 4.6.7) на временных репозиториях:
конфликт догона базы — сразу задача догона; охрана .claude/** при вливании и
перед «Готово» истории; запомненные решения конфликтов; файлы-магниты."""

from __future__ import annotations

import dataclasses
import subprocess
from pathlib import Path

import pytest
import sqlalchemy as sa
from domain.transition.engine import PROTECTED_DELETED, GateData, Subject, check_edge
from domain.transition.graph import Edge, FlowGraph, StatusDef
from infrastructure.git.protected_paths import (
    ProtectedPathDeletion,
    allowed_deletions,
    parse_patterns,
)
from infrastructure.git.worktree import MergeConflict, sync_task_branch
from repository.models import Chronicle, Notification, Tag, Task, TaskRelation, TaskTag
from sqlalchemy.ext.asyncio import async_sessionmaker

from daemon.scheduler.base_sync import SYNC_TAG
from daemon.scheduler.scheduler import Daemon

SKILL = ".claude/skills/hc/SKILL.md"
KEEP = ".claude/skills/keep/SKILL.md"
OLD = ".claude/skills/old/SKILL.md"
_TRUNCATE = (
    "TRUNCATE task, task_run, chronicle, notification, task_branch, checklist, "
    "checklist_item, task_artifact, task_stamp, task_relation, task_tag "
    "RESTART IDENTITY CASCADE"
)


def _git(cwd: Path, *args) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout.strip()


def _commit_all(wt: Path, msg: str) -> None:
    _git(wt, "add", "-A")
    _git(wt, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-m", msg)


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "proj"
    root.mkdir()
    subprocess.run(["git", "init", "-b", "main", str(root)], check=True, capture_output=True)
    _git(root, "config", "user.name", "t")
    _git(root, "config", "user.email", "t@t")
    _write(root / "README.md", "demo\n")
    _write(root / "app.css", "a {}\nb { color: red; }\nc {}\n")
    _write(root / "other.txt", "one\ntwo\nthree\n")
    _write(root / SKILL, "# правила\nстрока\n")
    _write(root / KEEP, "# соседний навык\n")
    _write(root / OLD, "# устаревший навык\n")
    _commit_all(root, "init")
    return root


@pytest.fixture
async def maker(_test_db, repo):
    await _test_db.dispose()
    mk = async_sessionmaker(_test_db, expire_on_commit=False)
    async with mk() as s:
        prev = (
            await s.execute(sa.text("SELECT path FROM project WHERE mnemonic = 'AH'"))
        ).scalar_one()
        await s.execute(sa.text(_TRUNCATE))
        await s.execute(
            sa.text("UPDATE project SET next_number = 50, path = :p WHERE mnemonic = 'AH'"),
            {"p": str(repo)},
        )
        await s.commit()
    yield mk
    async with mk() as s:
        await s.execute(sa.text(_TRUNCATE))
        await s.execute(sa.text("UPDATE project SET path = :p WHERE mnemonic = 'AH'"), {"p": prev})
        await s.commit()


async def _task(s, code: str, type_key: str, status: str, title: str = "Т", desc: str = ""):
    await s.execute(
        sa.text(
            "INSERT INTO task (id, project_id, code, task_type_id, title, description_md, "
            "status_key, flow_version_id, priority, author_id) "
            "SELECT gen_random_uuid(), p.id, :code, tt.id, :title, :d, :st, fv.id, "
            "'medium', u.id FROM project p, task_type tt, flow_version fv, \"user\" u "
            "WHERE p.mnemonic = 'AH' AND tt.key = :tk AND fv.task_type_id = tt.id "
            "AND fv.is_current AND fv.is_published AND u.name = 'Алексей'"
        ),
        {"code": code, "title": title, "st": status, "tk": type_key, "d": desc},
    )
    await s.commit()
    return await _by_code(s, code)


async def _by_code(s, code: str) -> Task:
    return (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()


async def _child(s, story: Task, code: str, status: str, desc: str = "") -> Task:
    child = await _task(s, code, "common_task", status, desc=desc)
    child.story_id = story.id
    await s.commit()
    return child


async def _notes(s, code: str) -> list[str]:
    task = await _by_code(s, code)
    return list(
        (await s.execute(sa.select(Chronicle.message).where(Chronicle.task_id == task.id)))
        .scalars()
        .all()
    )


async def _sync_tasks(s, story: Task) -> list[Task]:
    return list(
        (
            await s.execute(
                sa.select(Task)
                .join(TaskTag, TaskTag.task_id == Task.id)
                .join(Tag, Tag.id == TaskTag.tag_id)
                .where(Task.story_id == story.id, Tag.label == SYNC_TAG)
            )
        )
        .scalars()
        .all()
    )


async def _blockers(s, code: str) -> set[str]:
    task = await _by_code(s, code)
    return set(
        (
            await s.execute(
                sa.select(Task.code)
                .join(TaskRelation, TaskRelation.to_task == Task.id)
                .where(TaskRelation.from_task == task.id, TaskRelation.kind == "blocked_by")
            )
        ).scalars()
    )


async def _story_setup(maker, daemon, repo) -> Path:
    """История AH-1: работающий ребёнок AH-2 (рабочая копия), нестартовавшие
    AH-3 (todo) и AH-4 (pending), работающий AH-7 (in_review)."""
    async with maker() as s:
        story = await _task(s, "AH-1", "story", "in_progress", "Редизайн")
        await _child(s, story, "AH-2", "in_progress")
        await _child(s, story, "AH-3", "todo")
        await _child(s, story, "AH-4", "pending")
        await _child(s, story, "AH-7", "in_review")
        wt = await daemon._ensure_worktree(s, await _by_code(s, "AH-2"))
        await s.commit()
    return wt


def _diverge(repo: Path) -> Path:
    """История переделала app.css и «удалила» навык; база правит те же места."""
    swt = repo / ".harness" / "worktrees" / "AH-1"
    _write(swt / "app.css", "a {}\nb { color: blue; }\nc {}\n")
    (swt / SKILL).unlink()
    _commit_all(swt, "story: новая карточка, навык удалён ссылкой")
    _write(repo / "app.css", "a {}\nb { color: green; }\nc {}\n")
    _write(repo / SKILL, "# правила\nстрока\nновое правило\n")
    _commit_all(repo, "main: статус «Не выполнено» в старой карточке")
    return swt


# --- Т16 (4.6.1) -------------------------------------------------------------


async def test_base_sync_conflict_creates_one_sync_task(maker, repo):
    """AC-4.6.1.1, AC-4.6.1.2: одна задача догона с файлами и намерениями сторон;
    нестартовавшие дети ждут её, работающие — нет; повтор не плодит вторую."""
    daemon = Daemon(maker, runner=None)
    wt = await _story_setup(maker, daemon, repo)
    _diverge(repo)
    async with maker() as s:
        await daemon._sync_before_run(s, await _by_code(s, "AH-2"), wt, "work")
        await s.commit()
    async with maker() as s:
        story = await _by_code(s, "AH-1")
        tasks = await _sync_tasks(s, story)
        assert len(tasks) == 1
        sync = tasks[0]
        assert sync.title == "Догон main → история: конфликт"
        assert sync.priority == "high" and sync.status_key == "todo"
        desc = sync.description_md
        assert "`app.css`" in desc and f"`{SKILL}`" in desc
        assert "main: статус «Не выполнено» в старой карточке" in desc
        assert "story: новая карточка" in desc
        assert f"{SKILL} — удалён в истории, изменён в базе" in desc and "(Т21)" in desc
        assert "не принимай одну сторону целиком" in desc.lower() or "Не принимай" in desc
        assert set(sync.file_scope) == {"app.css", SKILL}
        labels = set(
            (
                await s.execute(
                    sa.select(Tag.label)
                    .join(TaskTag, TaskTag.tag_id == Tag.id)
                    .where(TaskTag.task_id == sync.id)
                )
            ).scalars()
        )
        assert {SYNC_TAG, "ui"} <= labels
        assert await _blockers(s, "AH-3") == {sync.code}
        assert await _blockers(s, "AH-4") == {sync.code}
        assert await _blockers(s, "AH-7") == set()
        assert await _blockers(s, "AH-2") == set()
        notes = await _notes(s, "AH-2")
        assert any(
            f"Догон «main» не выполнен: конфликт, заведена задача {sync.code}" in n for n in notes
        )
        assert not any("разрешает этап ПСИ" in n for n in notes)
        code = sync.code

    # повтор того же конфликта — та же задача
    async with maker() as s:
        await daemon._sync_before_run(s, await _by_code(s, "AH-2"), wt, "work")
        await s.commit()
    async with maker() as s:
        assert [t.code for t in await _sync_tasks(s, await _by_code(s, "AH-1"))] == [code]
        assert any(f"разрешает задача {code}" in n for n in await _notes(s, "AH-2"))

    # новый конфликтный файл — дописывается в ту же задачу
    swt = repo / ".harness" / "worktrees" / "AH-1"
    _write(swt / "other.txt", "one\nистория\nthree\n")
    _commit_all(swt, "story: other")
    _write(repo / "other.txt", "one\nбаза\nthree\n")
    _commit_all(repo, "main: other")
    async with maker() as s:
        await daemon._sync_before_run(s, await _by_code(s, "AH-2"), wt, "work")
        await s.commit()
    async with maker() as s:
        tasks = await _sync_tasks(s, await _by_code(s, "AH-1"))
        assert [t.code for t in tasks] == [code]
        assert "Повторный конфликт догона" in tasks[0].description_md
        assert "`other.txt`" in tasks[0].description_md
        assert "other.txt" in tasks[0].file_scope


async def test_sync_task_ah384_layout_daemon_merges_base(maker, repo):
    """AC-4.6.1.3 на раскладке AH-384: в копии задачи догона .claude — ссылка на
    живую папку инструментов (skip-worktree). База правит навык, история его
    удалила, плюс кодовый конфликт. Демон сам вливает базу: навык — из базы,
    app.css — коммитом с маркерами; агент сводит и коммитит при ссылке; живая
    папка не тронута; задуманное удаление из базы не останавливает вливание;
    следующий догон базы в историю — чистый."""
    from daemon.runner.tools_link import _link_agent_dir
    from daemon.scheduler.base_sync import (
        ConflictMarkersLeft,
        MarkerFile,
        sync_conflict_section,
    )

    daemon = Daemon(maker, runner=None)
    wt = await _story_setup(maker, daemon, repo)
    _diverge(repo)
    (repo / OLD).unlink()  # задуманное удаление в базе («Удаляет:» в задаче main)
    _commit_all(repo, "main: устаревший навык удалён")
    async with maker() as s:
        await daemon._sync_before_run(s, await _by_code(s, "AH-2"), wt, "work")
        await s.commit()
    async with maker() as s:
        sync = (await _sync_tasks(s, await _by_code(s, "AH-1")))[0]
        sync.status_key = "in_progress"
        await s.commit()
        swt_task = await daemon._ensure_worktree(s, sync)
        await s.commit()
        _link_agent_dir(str(repo / ".claude"), swt_task)  # как прогон агента
        live_mtime = (repo / SKILL).stat().st_mtime_ns
        story_branch = _git(repo / ".harness" / "worktrees" / "AH-1", "branch", "--show-current")
        parent, files = await daemon._sync_before_run(s, sync, swt_task, "work")
        await s.commit()
        notes = await _notes(s, sync.code)
    assert parent == story_branch and files == ["app.css"]
    assert all(isinstance(f, MarkerFile) for f in files)
    assert "`git merge` не нужен" in sync_conflict_section(parent, files)
    assert any("влита демоном" in n and SKILL in n for n in notes)
    assert (swt_task / ".claude").is_symlink()
    assert _git(swt_task, "show", f"HEAD:{SKILL}").endswith("новое правило")
    css = (swt_task / "app.css").read_text(encoding="utf-8")
    assert "<<<<<<<" in css and "|||||||" in css and ">>>>>>>" in css
    assert _git(swt_task, "status", "--porcelain") == ""
    assert _git(repo, "status", "--porcelain", "--", ".claude") == ""  # живая папка цела
    assert (repo / SKILL).stat().st_mtime_ns == live_mtime  # и не переписана через ссылку
    _git(swt_task, "merge-base", "--is-ancestor", "main", "HEAD")

    async with maker() as s:  # маркеры не сведены — вливание в историю стоп
        with pytest.raises(ConflictMarkersLeft) as caught:
            await daemon._merge_before_done(s, await _by_code(s, sync.code))
        assert caught.value.files == ["app.css"]
        assert caught.value.note.startswith("Вливание остановлено:")

    # агент сводит стороны при живой ссылке .claude — обычный коммит
    _write(swt_task / "app.css", "a {}\nb { color: blue; border-color: green; }\nc {}\n")
    _git(swt_task, "add", "app.css")
    _git(swt_task, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-m", "догон: сведено")
    assert _git(swt_task, "show", "--name-only", "--format=", "HEAD") == "app.css"
    assert _git(swt_task, "status", "--porcelain") == ""
    async with maker() as s:
        assert await daemon._sync_before_run(s, await _by_code(s, sync.code), swt_task, "work") == (
            story_branch,
            [],
        )
        await s.commit()
        await daemon._merge_before_done(s, await _by_code(s, sync.code))
    swt = repo / ".harness" / "worktrees" / "AH-1"
    assert (swt / SKILL).read_text(encoding="utf-8").endswith("новое правило\n")
    assert (swt / KEEP).exists() and not (swt / OLD).exists()
    st = await sync_task_branch(str(repo), "AH-1", "main", branch=story_branch)
    assert st == {"synced": False, "reason": "up_to_date"}


async def test_canceled_sync_task_releases_children(maker, repo):
    """Отменённая задача догона не держит нестартовавших детей вечно (обычный
    отменённый предшественник истории — держит)."""
    from usecase.task.blockers import open_blockers

    daemon = Daemon(maker, runner=None)
    wt = await _story_setup(maker, daemon, repo)
    _diverge(repo)
    async with maker() as s:
        await daemon._sync_before_run(s, await _by_code(s, "AH-2"), wt, "work")
        await s.commit()
    async with maker() as s:
        sync = (await _sync_tasks(s, await _by_code(s, "AH-1")))[0]
        assert [b.code for b in await open_blockers(s, await _by_code(s, "AH-3"))] == [sync.code]
        sync.status_key = "canceled"
        await s.commit()
        assert await open_blockers(s, await _by_code(s, "AH-3")) == []


async def test_sync_task_creation_failure_keeps_run_preparation(maker, repo, monkeypatch):
    """Сбой заведения задачи догона не роняет подготовку прогона (объекты
    сессии не истекают — без MissingGreenlet)."""
    import daemon.scheduler.base_sync as base_sync

    async def boom(*_a, **_k):
        raise RuntimeError("сбой заведения")

    monkeypatch.setattr(base_sync, "ensure_sync_task", boom)
    daemon = Daemon(maker, runner=None)
    wt = await _story_setup(maker, daemon, repo)
    _diverge(repo)
    async with maker() as s:
        child = await _by_code(s, "AH-2")
        parent, conflict = await daemon._sync_before_run(s, child, wt, "work")
        assert child.code == "AH-2"  # объект живой после сбоя
        await s.commit()
        notes = await _notes(s, "AH-2")
    assert conflict == [] and parent.startswith("story/")
    assert any("задачу догона завести не удалось" in n for n in notes)


async def test_dirty_story_worktree_raises_cleanup_notice(maker, repo):
    daemon = Daemon(maker, runner=None)
    wt = await _story_setup(maker, daemon, repo)
    swt = repo / ".harness" / "worktrees" / "AH-1"
    _write(repo / "other.txt", "one\nбаза\nthree\n")
    _commit_all(repo, "main: other")
    _write(swt / "other.txt", "грязь\n")  # не закоммичено, пересекается с базой
    async with maker() as s:
        await daemon._sync_before_run(s, await _by_code(s, "AH-2"), wt, "work")
        await s.commit()
    async with maker() as s:
        events = (
            (await s.execute(sa.select(Notification).where(Notification.code == "AH-1")))
            .scalars()
            .all()
        )
        assert [e.event_key for e in events] == ["story_worktree_dirty"]
        assert "нужна уборка рабочей копии истории" in events[0].message
        assert await _sync_tasks(s, await _by_code(s, "AH-1")) == []


# --- Т21 (4.6.6) -------------------------------------------------------------


def test_protected_patterns_and_allowed_lines():
    assert parse_patterns(None) == (".claude/**",)
    assert parse_patterns("off") == ()
    assert parse_patterns(".claude/**, docs/rules/") == (".claude/**", "docs/rules/")
    text = "Постановка\n- Удаляет: `.claude/skills/old/SKILL.md`, .claude/skills/x\n"
    assert allowed_deletions(text) == (".claude/skills/old/SKILL.md", ".claude/skills/x")


async def test_task_merge_deleting_protected_file_is_stopped(maker, repo):
    """AC-4.6.6.1: вливание задачи, удалившей .claude/skills/<навык>/SKILL.md,
    остановлено с перечнем; строка «Удаляет:» разрешает задуманное удаление."""
    daemon = Daemon(maker, runner=None)
    wt = await _story_setup(maker, daemon, repo)
    (wt / SKILL).unlink()
    _write(wt / "feature.txt", "фича\n")
    _commit_all(wt, "работа + случайно удалён навык")
    async with maker() as s:
        with pytest.raises(ProtectedPathDeletion) as caught:
            await daemon._merge_before_done(s, await _by_code(s, "AH-2"))
        assert isinstance(caught.value, MergeConflict)
        assert caught.value.files == [SKILL]
        task = await _by_code(s, "AH-2")
        await daemon._note_sibling_loss(s, task, None, caught.value.violations)
        await s.commit()
        notes = await _notes(s, "AH-2")
        body = next(n for n in notes if n.startswith("Вливание остановлено:"))
        assert "защищённые файлы" in body and SKILL in body
        assert "git checkout story/" in body and "«Удаляет: <путь>»" in body
    swt = repo / ".harness" / "worktrees" / "AH-1"
    assert (swt / SKILL).exists() and not (swt / "feature.txt").exists()

    async with maker() as s:
        task = await _by_code(s, "AH-2")
        task.description_md = f"Убрать устаревший навык.\nУдаляет: {SKILL}\n"
        await s.commit()
        await daemon._merge_before_done(s, await _by_code(s, "AH-2"))
    assert not (swt / SKILL).exists() and (swt / "feature.txt").exists()


def _done_graph() -> FlowGraph:
    statuses = {
        k: StatusDef(
            key=k,
            label=k,
            checklist_gate=None,
            is_entry=(k == "in_testing"),
            is_terminal=(k == "done"),
            is_blocking=False,
            alias=None,
        )
        for k in ("in_testing", "done")
    }
    edges = (Edge("in_testing", "done", "human", "", None, False, False, False),)
    graph = FlowGraph(flow_version_id="v", statuses=statuses, edges=edges)
    object.__setattr__(graph, "_by_from", {"in_testing": edges})
    return graph


async def test_story_with_deleted_protected_file_cannot_go_done(maker, repo):
    """AC-4.6.6.2: история, ветка которой удаляет защищённый файл относительно
    базы, не переходит в «Готово»; причина называет файл."""
    from usecase.task.gates import load_gate_data

    daemon = Daemon(maker, runner=None)
    await _story_setup(maker, daemon, repo)
    swt = repo / ".harness" / "worktrees" / "AH-1"
    (swt / SKILL).unlink()
    _commit_all(swt, "story: навык удалён ссылкой")
    async with maker() as s:
        gates = await load_gate_data(s, await _by_code(s, "AH-1"))
    assert gates.protected_deletions == (SKILL,)
    gates = dataclasses.replace(gates, plan_stale=None)  # ПСИ-план истории — не предмет теста
    decision = check_edge(_done_graph(), "in_testing", "done", Subject(kind="human"), gates)
    assert not decision.allowed and decision.code == PROTECTED_DELETED
    assert SKILL in decision.reason
    assert check_edge(
        _done_graph(), "in_testing", "done", Subject(kind="human"), GateData()
    ).allowed

    async with maker() as s:  # задуманное удаление — строкой постановки ребёнка
        child = await _by_code(s, "AH-3")
        child.description_md = f"Удаляет: {SKILL}"
        await s.commit()
        gates = await load_gate_data(s, await _by_code(s, "AH-1"))
    assert gates.protected_deletions == ()


# --- Т22 (4.6.7) -------------------------------------------------------------


async def test_rerere_replays_recorded_resolution_with_chronicle(maker, repo):
    """AC-4.6.7.1: конфликт, решённый один раз, при повторе применяется сам;
    в хронике есть запись."""
    daemon = Daemon(maker, runner=None)
    async with maker() as s:
        first = await _task(s, "AH-5", "common_task", "in_progress")
        wt5 = await daemon._ensure_worktree(s, first)
        second = await _task(s, "AH-6", "common_task", "in_progress")
        wt6 = await daemon._ensure_worktree(s, second)
        await s.commit()
    assert _git(repo, "config", "--get", "rerere.enabled") == "true"
    for wt in (wt5, wt6):
        _write(wt / "other.txt", "one\nзадача\nthree\n")
        _commit_all(wt, "task: other")
    _write(repo / "other.txt", "one\nбаза\nthree\n")
    _commit_all(repo, "main: other")

    # агент первой задачи решает конфликт сам — решение запоминается
    subprocess.run(["git", "merge", "main"], cwd=wt5, capture_output=True)
    _write(wt5 / "other.txt", "one\nбаза и задача\nthree\n")
    _git(wt5, "add", "other.txt")
    _git(wt5, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "--no-edit")

    async with maker() as s:
        parent, conflict = await daemon._sync_before_run(s, await _by_code(s, "AH-6"), wt6, "work")
        await s.commit()
        notes = await _notes(s, "AH-6")
    assert parent == "main" and conflict == []
    assert (wt6 / "other.txt").read_text(encoding="utf-8") == "one\nбаза и задача\nthree\n"
    assert any("Применено запомненное решение конфликта: other.txt" in n for n in notes)
    _git(wt6, "merge-base", "--is-ancestor", "main", "HEAD")


# --- Т18 (4.6.3 п.1) ---------------------------------------------------------


async def test_magnets_long_file_changed_by_two_tasks(maker, repo):
    """AC-4.6.3.1: файл выше порога, который правили две задачи за 14 дней, —
    в списке магнитов; короткий общий и длинный одиночный — нет."""
    from daemon.config import load_daemon_settings
    from daemon.scheduler.magnets import magnet_files, tick_magnets

    _write(repo / "big.css", "".join(f".r{i} {{}}\n" for i in range(700)))
    _write(repo / "solo.css", "".join(f".s{i} {{}}\n" for i in range(700)))
    _commit_all(repo, "стили")
    daemon = Daemon(maker, runner=None)
    async with maker() as s:
        wts = {}
        for code in ("AH-5", "AH-6", "AH-8"):
            wts[code] = await daemon._ensure_worktree(
                s, await _task(s, code, "common_task", "in_progress")
            )
        await s.commit()
    for code in ("AH-5", "AH-6"):
        _write(
            wts[code] / "big.css", "".join(f".r{i} {{}}\n" for i in range(700)) + f"/* {code} */\n"
        )
        _write(wts[code] / "app.css", f"a {{}} /* {code} */\n")
        _commit_all(wts[code], f"{code}: стили")
    _write(wts["AH-8"] / "solo.css", "/* один */\n")
    _commit_all(wts["AH-8"], "AH-8: стили")

    clear = sa.text("DELETE FROM app_setting WHERE key LIKE 'merge.magnets.%'")
    async with maker() as s:
        await s.execute(clear)  # суточная отметка от тиков других тестов
        await s.commit()
        cfg = await load_daemon_settings(s)
        assert await tick_magnets(s, cfg) >= 1
        project_id = (await _by_code(s, "AH-5")).project_id
        assert await magnet_files(s, project_id) == ["big.css"]
        from daemon.scheduler.file_scope import hot_file_patterns

        assert "big.css" in await hot_file_patterns(s, project_id)  # магнит — горячий файл
        assert await tick_magnets(s, cfg) == 0  # сегодня уже считали
        await s.execute(clear)
        await s.commit()
