"""FNR-22 4.1.3: повторное использование печатей и проверок с учётом ветки истории.

Догон, принёсший файл из маски интерфейса, сжигает печати и пере-использование
пачки; проверки областей e2e/visual/story исполняются заново всегда; решение о
пере-использовании принимается по каждой проверке (новая пачка — полная)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import sqlalchemy as sa
from repository.models import AppSetting, Task, User
from usecase.task.verify_stamp import (
    UI_MASK_DEFAULT,
    in_ui_mask,
    mint_stamp,
    parse_ui_mask,
    stamp_valid,
)

from daemon.checks import CheckDef, load_checks, select_checks
from daemon.runner.agent_runner import RunReport
from daemon.scheduler.check_reuse import CARRIED_PREFIX
from tests.daemon.test_heartbeat_retry import _maker, _ready_task
from tests.daemon.test_oracles_flow import (
    _cfg,
    _Daemon,
    _git,
    _project_path,
    _reserve,
    _restore_project_path,
    _write_checks,
)
from tests.daemon.test_verify_stamp import (  # noqa: F401 — фикстура repo
    _branch_commit,
    _stamp_task,
    _task_by_code,
    repo,
)

GIT_ID = ("-c", "user.name=t", "-c", "user.email=t@t")


def _sync_parent(root: Path, task_code: str, filename: str) -> None:
    """Коммит в родителе (main как ветка истории) и чистый догон в ветку задачи."""
    _git(root, "checkout", "-q", "main")
    target = root / filename
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("чужая правка\n", encoding="utf-8")
    _git(root, "add", ".")
    _git(root, *GIT_ID, "commit", "-qm", f"сосед: {filename}")
    _git(root, "checkout", "-q", f"task/{task_code}")
    _git(root, *GIT_ID, "merge", "-q", "--no-ff", "--no-edit", "main")


def test_ui_mask_parse_and_match():
    assert parse_ui_mask(None) == UI_MASK_DEFAULT
    assert parse_ui_mask("") == UI_MASK_DEFAULT
    assert parse_ui_mask("[]") == ()
    assert parse_ui_mask('["web/**"]') == ("web/**",)
    assert parse_ui_mask("web/**, ui/**") == ("web/**", "ui/**")
    assert in_ui_mask("ai-harness/frontend/src/styles.css", UI_MASK_DEFAULT)
    assert in_ui_mask("frontend/src/App.tsx", UI_MASK_DEFAULT)
    assert not in_ui_mask("ai-harness/backend/src/app.py", UI_MASK_DEFAULT)


def test_visual_and_story_scopes():
    """visual — как e2e (только приёмка); story — пакет истории, не прогон задачи."""
    defs = [
        CheckDef(id="vis", title="Визуальная сверка", cmd="true", scope="visual"),
        CheckDef(id="story", title="Пакет истории", cmd="true", scope="story"),
        CheckDef(id="lint", title="Линт", cmd="true"),
    ]
    work = {d.id for d, _ in select_checks(defs, "in_progress", "work", profile="fast")}
    acc = {d.id for d, _ in select_checks(defs, "in_testing", "acceptance", profile="full")}
    assert work == {"lint"}
    assert acc == {"vis", "lint"}


def test_load_checks_accepts_new_scopes(tmp_path):
    _write_checks(
        tmp_path,
        [
            {"id": "vis", "cmd": "true", "scope": "visual"},
            {"id": "st", "cmd": "true", "scope": "story"},
            {"id": "x", "cmd": "true", "scope": "nonsense"},
        ],
    )
    scopes = {d.id: d.scope for d in load_checks(tmp_path)}
    assert scopes == {"vis": "visual", "st": "story", "x": ""}


async def test_sync_with_ui_file_burns_review_stamp(_test_db, repo):  # noqa: F811
    """AC-4.1.3.1: после печати в ветку истории влит сосед, меняющий общий файл
    стилей; задача подтягивает ветку — печать сожжена, этап идёт снова."""
    _branch_commit(repo, "AH-ST", "ai-harness/frontend/src/feature.tsx", "x", "work")
    maker, _tid, _agent, _code = await _stamp_task(_test_db, repo, "in_review")
    async with maker() as s:
        task = await _task_by_code(s, "AH-ST")
        await mint_stamp(s, task, "review")
        await s.commit()
    _sync_parent(repo, "AH-ST", "ai-harness/frontend/src/styles.css")
    async with maker() as s:
        task = await _task_by_code(s, "AH-ST")
        assert await stamp_valid(s, task, "review") is None


async def test_backend_task_keeps_stamp_on_ui_sync(_test_db, repo):  # noqa: F811
    """Свой вклад задачи — только бэкенд: чужой файл стилей в догоне на её
    результат не влияет, печать держится."""
    _branch_commit(repo, "AH-ST", "app/feature.py", "x", "work")
    maker, _tid, _agent, _code = await _stamp_task(_test_db, repo, "in_review")
    async with maker() as s:
        task = await _task_by_code(s, "AH-ST")
        await mint_stamp(s, task, "review")
        await s.commit()
    _sync_parent(repo, "AH-ST", "ai-harness/frontend/src/styles.css")
    async with maker() as s:
        task = await _task_by_code(s, "AH-ST")
        assert await stamp_valid(s, task, "review") is not None


async def test_sync_outside_mask_keeps_stamp_and_mask_off(_test_db, repo):  # noqa: F811
    """AC-4.1.3.3: догон без файлов маски печать держит (FNR-19); «[]» в
    настройке отключает правило и для файлов интерфейса."""
    _branch_commit(repo, "AH-ST", "app/feature.py", "x", "work")
    maker, _tid, _agent, _code = await _stamp_task(_test_db, repo, "in_review")
    async with maker() as s:
        task = await _task_by_code(s, "AH-ST")
        await mint_stamp(s, task, "review")
        await s.commit()
    _sync_parent(repo, "AH-ST", "ai-harness/backend/src/other.py")
    async with maker() as s:
        task = await _task_by_code(s, "AH-ST")
        assert await stamp_valid(s, task, "review") is not None
    async with maker() as s:
        s.add(AppSetting(key="stamps.ui_mask", value="[]"))
        await s.commit()
    try:
        _sync_parent(repo, "AH-ST", "ai-harness/frontend/src/styles.css")
        async with maker() as s:
            task = await _task_by_code(s, "AH-ST")
            assert await stamp_valid(s, task, "review") is not None
    finally:
        async with maker() as s:
            await s.execute(sa.delete(AppSetting).where(AppSetting.key == "stamps.ui_mask"))
            await s.commit()


def _repo_with_checks(tmp_path: Path, code: str, checks: list[dict]) -> Path:
    repo_dir = tmp_path / "proj"
    repo_dir.mkdir()
    subprocess.run(["git", "init", "-b", "main", str(repo_dir)], check=True, capture_output=True)
    (repo_dir / "mod.py").write_text("x = 1\n", encoding="utf-8")
    _write_checks(repo_dir, checks)
    _git(repo_dir, "add", ".")
    _git(repo_dir, *GIT_ID, "commit", "-qm", "init")
    _git(repo_dir, "checkout", "-q", "-b", f"task/{code}")
    return repo_dir


async def _run(maker, daemon, code, agent_id, cwd: Path, cfg, checks, status: str):
    from daemon.runner.reservation import release_reservation

    (cwd / ".harness" / "checks.json").write_text(json.dumps({"checks": checks}), "utf-8")
    async with maker() as s:
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        agent = await s.get(User, agent_id)
        run_id = await _reserve(s, task, agent_id)
    await daemon._after_run(
        task, agent, RunReport(status="success", summary_md="работа"), run_id, str(cwd), status, cfg
    )
    async with maker() as s:
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        await release_reservation(s, task.id, run_id)


async def _latest_batch(maker, code) -> list[tuple[str, str | None]]:
    async with maker() as s:
        tid = (await s.execute(sa.select(Task.id).where(Task.code == code))).scalar_one()
        rows = (
            await s.execute(
                sa.text(
                    'SELECT "check", detail FROM task_check WHERE task_id = :t AND batch_id = '
                    "(SELECT batch_id FROM task_check WHERE task_id = :t "
                    'ORDER BY created_at DESC LIMIT 1) ORDER BY "check"'
                ),
                {"t": str(tid)},
            )
        ).all()
    return [(r[0], r[1]) for r in rows]


def _count(path: Path) -> int:
    return len(path.read_text(encoding="utf-8").splitlines()) if path.exists() else 0


async def test_e2e_and_visual_rerun_style_carried(_test_db, tmp_path):
    """AC-4.1.3.2: при неизменной дельте e2e и визуальная сверка исполняются
    заново, стиль переносится из зелёной пачки; новая пачка полная, и
    пере-использование работает и на следующем прогоне."""
    agent_id, code = await _ready_task(_test_db, status="in_testing")
    maker = _maker(_test_db)
    daemon = _Daemon(maker)
    cfg = await _cfg(maker)
    checks = [
        {"id": "style", "title": "Стиль", "cmd": "echo s >> ../style_runs.txt"},
        {"id": "e2e", "title": "E2E", "cmd": "echo e >> ../e2e_runs.txt", "scope": "e2e"},
        {"id": "vis", "title": "Вид", "cmd": "echo v >> ../vis_runs.txt", "scope": "visual"},
    ]
    repo_dir = _repo_with_checks(tmp_path, code, checks)
    # FNR-22 4.2.1: e2e/visual без паспорта проверки проекта — неизвестность
    (repo_dir / ".harness" / "passport.json").write_text(
        '{"start": "true", "stop": "true", "health": "", "urls": {"web": "http://x"}}',
        encoding="utf-8",
    )
    async with maker() as s:
        old = await _project_path(s, repo_dir)
    try:
        for _ in range(3):
            await _run(maker, daemon, code, agent_id, repo_dir, cfg, checks, "in_testing")
        assert _count(tmp_path / "style_runs.txt") == 1
        assert _count(tmp_path / "e2e_runs.txt") == 3
        assert _count(tmp_path / "vis_runs.txt") == 3
        batch = await _latest_batch(maker, code)
        assert [c for c, _d in batch] == ["e2e", "style", "vis"]
        details = dict(batch)
        assert details["style"].startswith(CARRIED_PREFIX)
        assert not (details["e2e"] or "").startswith(CARRIED_PREFIX)
    finally:
        async with maker() as s:
            await _restore_project_path(s, old)


async def test_sync_with_ui_file_reruns_reused_checks(_test_db, tmp_path):
    """AC-4.1.3.1 для проверок: догон с файлом интерфейса — полный перегон;
    догон без файлов маски — пачка переносится (FNR-19)."""
    agent_id, code = await _ready_task(_test_db, status="in_progress")
    maker = _maker(_test_db)
    daemon = _Daemon(maker)
    cfg = await _cfg(maker)
    checks = [{"id": "style", "title": "Стиль", "cmd": "echo s >> ../style_runs.txt"}]
    repo_dir = _repo_with_checks(tmp_path, code, checks)
    # задача интерфейсная: свой вклад задевает маску (иначе догон фронтенда не важен)
    (repo_dir / "frontend" / "src").mkdir(parents=True)
    (repo_dir / "frontend" / "src" / "own.tsx").write_text("export {}\n", encoding="utf-8")
    _git(repo_dir, "add", ".")
    _git(repo_dir, *GIT_ID, "commit", "-qm", "своя правка интерфейса")
    async with maker() as s:
        old = await _project_path(s, repo_dir)
    try:
        await _run(maker, daemon, code, agent_id, repo_dir, cfg, checks, "in_progress")
        await _run(maker, daemon, code, agent_id, repo_dir, cfg, checks, "in_progress")
        assert _count(tmp_path / "style_runs.txt") == 1
        _sync_parent(repo_dir, code, "backend/other.py")
        await _run(maker, daemon, code, agent_id, repo_dir, cfg, checks, "in_progress")
        assert _count(tmp_path / "style_runs.txt") == 1
        _sync_parent(repo_dir, code, "frontend/src/styles.css")
        await _run(maker, daemon, code, agent_id, repo_dir, cfg, checks, "in_progress")
        assert _count(tmp_path / "style_runs.txt") == 2
    finally:
        async with maker() as s:
            await _restore_project_path(s, old)
