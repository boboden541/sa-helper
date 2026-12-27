"""FNR-22 4.6.2 п.4, 4.6.4, 4.6.5: правки вне охвата и «только форматирование»
в контексте ревьюера, зона активной истории — предупреждение в хронике и контексте."""

from __future__ import annotations

import subprocess
from pathlib import Path

import sqlalchemy as sa
from repository.models import Chronicle, Task

from tests.daemon.test_fnr22_story_children import _fresh, _mk
from tests.daemon.test_oracles_flow import _project_path, _restore_project_path
from tests.daemon.test_verify_stamp import repo  # noqa: F401 — фикстура временного репо

GIT_ID = ("-c", "user.name=t", "-c", "user.email=t@t")


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)


def _prepare_branch(root: Path, code: str) -> None:
    """main: app/a.py, other/b.py, style.css; ветка задачи: смысловая правка в
    охвате, смысловая вне охвата, только пробелы в style.css."""
    for rel, text in (
        ("app/a.py", "x = 1\n"),
        ("other/b.py", "y = 1\n"),
        ("style.css", "a{b:c}\n"),
    ):
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    _git(root, "add", ".")
    _git(root, *GIT_ID, "commit", "-qm", "base")
    _git(root, "checkout", "-qb", f"task/{code}")
    (root / "app/a.py").write_text("x = 2\n", encoding="utf-8")
    (root / "other/b.py").write_text("y = 2\n", encoding="utf-8")
    (root / "style.css").write_text("a { b:c }\n\n", encoding="utf-8")
    _git(root, "add", ".")
    _git(root, *GIT_ID, "commit", "-qm", "work")
    _git(root, "checkout", "-q", "main")


async def test_reviewer_sees_out_of_scope_and_format_only(_test_db, repo):  # noqa: F811
    """AC-4.6.2.3, AC-4.6.5.1: ревьюер видит файлы вне охвата и правку, которая
    только форматирует; исполнитель на работе этих перечней не получает."""
    from usecase.task.scope_bundle import scope_block

    _prepare_branch(repo, "AH-1")
    maker = await _fresh(_test_db)
    async with maker() as s:
        old = await _project_path(s, repo)
    try:
        async with maker() as s:
            task = await _mk(s, "AH-1", "common_task", "in_review", scope=["app/**"])
            await s.commit()
            block = await scope_block(s, task, "common_task")
            assert "Объявленный охват" in block and "`app/**`" in block
            outside = block.split("ВНЕ охвата", 1)[1].split("ТОЛЬКО форматирования", 1)[0]
            assert "- other/b.py" in outside and "app/a.py" not in outside
            fmt = block.split("ТОЛЬКО форматирования", 1)[1]
            assert "- style.css" in fmt and "other/b.py" not in fmt
            task.status_key = "in_progress"
            await s.commit()
            work = await scope_block(s, task, "common_task")
            assert "ВНЕ охвата" not in work and "ТОЛЬКО форматирования" not in work
    finally:
        async with maker() as s:
            await _restore_project_path(s, old)


async def test_zone_of_active_story_warns(_test_db, repo):  # noqa: F811
    """AC-4.6.4.1/4.6.4.2: одиночная задача правит файл зоны активной истории —
    предупреждение в контексте и одна запись в хронике; вне зоны — тишина."""
    from usecase.task.scope_bundle import scope_block

    from daemon.scheduler.file_scope import note_zone_hits

    _prepare_branch(repo, "AH-3")
    maker = await _fresh(_test_db)
    async with maker() as s:
        old = await _project_path(s, repo)
    try:
        async with maker() as s:
            await _mk(s, "AH-1", "story", "in_progress", scope=["app/**"])
            await _mk(s, "AH-2", "story", "in_progress", scope=["web/**"])
            task = await _mk(s, "AH-3", "common_task", "in_progress", scope=["app/**"])
            await s.commit()
            block = await scope_block(s, task, "common_task")
            assert "задевает зону истории AH-1 (app/a.py)" in block
            assert "AH-2" not in block
            assert await note_zone_hits(s, task) == 1
            await note_zone_hits(s, task)
            await s.commit()
            notes = (
                (await s.execute(sa.select(Chronicle.message).where(Chronicle.task_id == task.id)))
                .scalars()
                .all()
            )
            assert notes == ["Задевает зону истории AH-1 (app/a.py)"]
            # ребёнок самой истории свою зону не «задевает»
            story = (await s.execute(sa.select(Task).where(Task.code == "AH-1"))).scalar_one()
            task.story_id = story.id
            await s.commit()
            assert "зону истории" not in (await scope_block(s, task, "common_task") or "")
    finally:
        async with maker() as s:
            await _restore_project_path(s, old)


async def test_file_scope_in_api(client):
    """4.6.2 п.1: карточка отдаёт fileScope, человек правит; кривой путь — 400."""
    res = await client.post(
        "/api/v1/tasks",
        json={
            "projectId": "AH",
            "type": "common_task",
            "title": "Охват",
            "priority": "medium",
            "authorTag": "by_human",
            "fileScope": ["frontend/src/**"],
        },
    )
    assert res.status_code == 200, res.text
    code = res.json()["code"]
    assert (await client.get(f"/api/v1/tasks/{code}")).json()["fileScope"] == ["frontend/src/**"]
    res = await client.patch(f"/api/v1/tasks/{code}", json={"fileScope": ["a/**", "./b.css"]})
    assert res.status_code == 200, res.text
    assert (await client.get(f"/api/v1/tasks/{code}")).json()["fileScope"] == ["a/**", "b.css"]
    res = await client.patch(f"/api/v1/tasks/{code}", json={"fileScope": ["../etc"]})
    assert res.status_code == 400, res.text
    res = await client.patch(f"/api/v1/tasks/{code}", json={"fileScope": []})
    assert res.status_code == 200
    assert (await client.get(f"/api/v1/tasks/{code}")).json()["fileScope"] is None
