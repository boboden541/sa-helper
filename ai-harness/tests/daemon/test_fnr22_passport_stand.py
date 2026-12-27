"""FNR-22 4.2.1: стенд по паспорту проверки проекта и неизвестность без него."""

from __future__ import annotations

import asyncio
import json
import subprocess
from pathlib import Path

import sqlalchemy as sa
from infrastructure.passport import NO_PASSPORT
from repository.models import Task

from tests.daemon.test_heartbeat_retry import _maker, _ready_task


def _passport(root: Path, data: dict) -> None:
    (root / ".harness").mkdir(parents=True, exist_ok=True)
    (root / ".harness" / "passport.json").write_text(json.dumps(data), encoding="utf-8")


def _checks(root: Path, checks: list[dict]) -> None:
    (root / ".harness").mkdir(parents=True, exist_ok=True)
    (root / ".harness" / "checks.json").write_text(json.dumps({"checks": checks}), "utf-8")


async def _health_server():
    async def handle(reader, writer):
        await reader.read(1024)
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok")
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    return server, server.sockets[0].getsockname()[1]


async def _set_project_path(maker, code: str, path: Path) -> str | None:
    from repository.models import Project

    async with maker() as s:
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        project = await s.get(Project, task.project_id)
        old, project.path = project.path, str(path)
        await s.commit()
        return old


async def test_task_stand_by_passport_and_context_block(_test_db, tmp_path):
    """AC-4.2.1.2: демон поднимает стенд задачи командами паспорта, ждёт
    готовности, блок контекста собран из паспорта; данные загружаются один раз;
    закрытая задача — стенд снят командой stop паспорта."""
    from daemon.scheduler.scheduler import Daemon

    agent_id, code = await _ready_task(_test_db)
    maker = _maker(_test_db)
    server, port = await _health_server()
    root = tmp_path / "proj"
    root.mkdir()
    _passport(
        root,
        {
            "start": f"echo up >> started.txt && printf 'AH_BACKEND_PORT={port}\\n' > "
            ".env.stand.{code_lc}",
            "stop": "echo {code} >> stopped.txt",
            "health": "{api}/healthz",
            "start_timeout_sec": 20,
            "env_file": ".env.stand.{code_lc}",
            "urls": {"api": "http://127.0.0.1:{env.AH_BACKEND_PORT}"},
            "seed": "echo seed >> seeded.txt",
            "notes": ["живой трекер только на чтение"],
        },
    )
    daemon = Daemon(maker, runner=None)
    old = await _set_project_path(maker, code, root)
    try:
        async with maker() as s:
            task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
            block = await daemon._passport_stand(s, task, str(root), code)
            again = await daemon._passport_stand(s, task, str(root), code)
        assert block and f"API стенда: http://127.0.0.1:{port}" in block
        assert "живой трекер только на чтение" in block and "вход: не требуется" in block
        assert again == block
        assert (root / "started.txt").read_text().count("up") == 2
        assert (root / "seeded.txt").read_text().count("seed") == 1, "данные — один раз"
        async with maker() as s:
            ref = (
                await s.execute(
                    sa.text("SELECT ref FROM qa_resource WHERE ref = :r"), {"r": f"stand:{code}"}
                )
            ).scalar_one()
            assert ref == f"stand:{code}"
            await s.execute(sa.update(Task).where(Task.code == code).values(status_key="done"))
            await s.commit()
            assert await daemon._reap_closed_task_stands(s) == 1
        assert (root / "stopped.txt").read_text().strip() == code
    finally:
        server.close()
        await _set_project_path(maker, code, Path(old) if old else root)


async def test_stand_failure_and_no_passport(_test_db, tmp_path):
    from daemon.scheduler.scheduler import Daemon

    _agent, code = await _ready_task(_test_db)
    maker = _maker(_test_db)
    daemon = Daemon(maker, runner=None)
    root = tmp_path / "proj"
    root.mkdir()
    async with maker() as s:
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        assert await daemon._passport_stand(s, task, str(root), code) is None, "без паспорта"
        _passport(root, {"start": "exit 3", "stop": "true", "health": "", "urls": {"web": "x"}})
        assert await daemon._passport_stand(s, task, str(root), code) is None
        note = (
            await s.execute(
                sa.text(
                    "SELECT message FROM chronicle WHERE task_id = :t ORDER BY created_at DESC"
                ),
                {"t": str(task.id)},
            )
        ).scalar_one()
        assert "Стенд задачи не поднялся" in note


def _repo(root: Path) -> Path:
    root.mkdir()
    for args in (
        ["init", "-q", "-b", "main"],
        ["config", "user.email", "t@t"],
        ["config", "user.name", "t"],
    ):
        subprocess.run(["git", *args], cwd=root, check=True)
    (root / "a.txt").write_text("a\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=root, check=True)
    subprocess.run(["git", "commit", "-qm", "base"], cwd=root, check=True)
    return root


async def test_e2e_without_passport_is_unknown_and_task_branch_passport_ignored(tmp_path):
    """AC-4.2.1.1: e2e/visual без паспорта — неизвестность «нет паспорта проверки
    проекта», прочие проверки исполняются. AC-4.2.1.4: паспорт в ветке задачи до
    вливания не действует — читается основная копия."""
    from daemon.scheduler.scheduler import Daemon

    root = _repo(tmp_path / "repo")
    _checks(
        root,
        [
            {"id": "style", "title": "Стиль", "cmd": "true"},
            {"id": "e2e", "title": "E2E", "cmd": "true", "scope": "e2e"},
        ],
    )
    wt = tmp_path / "wt"
    subprocess.run(
        ["git", "worktree", "add", "-q", "-b", "task/X-1", str(wt)], cwd=root, check=True
    )
    _passport(wt, {"start": "true", "stop": "true", "health": "", "urls": {"web": "x"}})
    daemon = Daemon(None, runner=None)
    out = await daemon._run_project_checks(
        str(root), str(wt), "in_testing", "acceptance", {"daemon.check_timeout_seconds": "30"}
    )
    by_id = {o.check: o for o in out}
    assert by_id["style"].passed and not by_id["style"].unknowns
    assert not by_id["e2e"].passed and by_id["e2e"].unknowns == [NO_PASSPORT]
    _passport(root, {"start": "true", "stop": "true", "health": "", "urls": {"web": "x"}})
    out = await daemon._run_project_checks(
        str(root), str(wt), "in_testing", "acceptance", {"daemon.check_timeout_seconds": "30"}
    )
    assert all(o.passed and not o.unknowns for o in out), "паспорт основной копии принят"
    _passport(root, {"start": "true", "stop": "true", "health": "", "urls": {}})
    out = await daemon._run_project_checks(
        str(root), str(wt), "in_testing", "acceptance", {"daemon.check_timeout_seconds": "30"}
    )
    e2e = {o.check: o for o in out}["e2e"]
    assert e2e.unknowns and "паспорт проверки проекта не принят" in e2e.unknowns[0]


async def test_bring_up_gets_copy_under_test_as_cwd(tmp_path):
    """Пакет истории: {cwd} команды start — копия проверяемого кода, сама команда
    исполняется из основной копии (там инфраструктура стенда)."""
    from infrastructure.passport import parse_passport

    from daemon.scheduler.stand_passport import bring_up

    root, copy = tmp_path / "root", tmp_path / "copy"
    root.mkdir()
    copy.mkdir()
    p = parse_passport(
        {"start": "echo {cwd} > got.txt", "stop": "true", "health": "", "urls": {"web": "w"}}
    )
    up = await bring_up(p, root, "AH-1", src=copy)
    assert up.ok and up.values["cwd"] == str(copy)
    assert (root / "got.txt").read_text().strip() == str(copy)
    up = await bring_up(p, root, "AH-1")
    assert (root / "got.txt").read_text().strip() == str(root)
