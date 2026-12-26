"""Досье из отчёта агента, временная ссылка на папку инструментов для прогонов
без worktree (анализ, QA) и команды в контексте прогона (реестр инструментов)."""

from __future__ import annotations

import json
from dataclasses import dataclass

import sqlalchemy as sa
from repository.models import AppSetting, Chronicle, Task, ToolArtifact, User

from daemon.runner import agent_runner as ar
from daemon.runner.tools_link import link_tools_for_cwd, unlink_tools_for_cwd
from daemon.scheduler.scheduler import Daemon
from tests.daemon.test_heartbeat_retry import _maker, _ready_task

DOSSIER = "sa_documentation/FNR/FNR_5"


def test_report_dossier_field():
    text = json.dumps(
        {"status": "success", "summary_md": "готово", "dossier_path": f"  {DOSSIER}/task.md  "}
    )
    assert ar.parse_report(text).dossier_path == f"{DOSSIER}/task.md"
    for empty in (42, "   ", None, ["x"]):
        raw = json.dumps({"status": "success", "dossier_path": empty})
        assert ar.parse_report(raw).dossier_path is None
    long = json.dumps({"status": "success", "dossier_path": "x" * 600})
    assert ar.parse_report(long).dossier_path == "x" * 500
    # битый JSON — мягкий разбор тоже вынимает путь
    broken = '{"status": "success", "summary_md": "плохой "json", "dossier_path": "FNR/x"}'
    assert ar.parse_report(broken).dossier_path == "FNR/x"


async def test_apply_report_saves_dossier_once(_test_db):
    agent_id, code = await _ready_task(_test_db)
    maker = _maker(_test_db)
    daemon = Daemon(maker, runner=None)
    async with maker() as s:
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        agent = await s.get(User, agent_id)
        report = ar.RunReport(
            status="success", summary_md="постановка готова", dossier_path=DOSSIER
        )
        await daemon._apply_report(s, task, agent, report, {})
    async with maker() as s:
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        assert task.dossier_path == DOSSIER
        messages = (
            (await s.execute(sa.select(Chronicle.message).where(Chronicle.task_id == task.id)))
            .scalars()
            .all()
        )
        assert any(DOSSIER in m for m in messages), "путь досье оставляет след в хронике"
        agent = await s.get(User, agent_id)
        later = ar.RunReport(status="success", summary_md="второй", dossier_path="FNR/other")
        await daemon._apply_report(s, task, agent, later, {})
    async with maker() as s:
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        assert task.dossier_path == DOSSIER, "позже пришедший путь не перезаписывает досье"


def _mk_dirs(tmp_path):
    tools = tmp_path / "tools"
    (tools / "commands").mkdir(parents=True)
    (tools / "commands" / "x.md").write_text("---\ndescription: x\n---\n", encoding="utf-8")
    proj = tmp_path / "proj"
    (proj / ".git").mkdir(parents=True)
    return tools, proj


async def test_tools_link_is_temporary_and_refcounted(tmp_path):
    tools, proj = _mk_dirs(tmp_path)
    link = proj / ".claude"
    note = await link_tools_for_cwd(str(tools), str(proj))
    assert "подключена" in note and link.is_symlink()
    assert "/.claude" in (proj / ".git" / "info" / "exclude").read_text(encoding="utf-8").split()
    # второй прогон в том же каталоге — ссылка общая
    assert "подключена" in await link_tools_for_cwd(str(tools), str(proj))
    await unlink_tools_for_cwd(str(tools), str(proj))
    assert link.is_symlink(), "первый закончившийся прогон не снимает ссылку при живом втором"
    await unlink_tools_for_cwd(str(tools), str(proj))
    assert not link.exists() and not link.is_symlink(), "последний прогон снимает ссылку"
    assert await link_tools_for_cwd(None, str(proj)) is None
    await unlink_tools_for_cwd(str(tools), str(proj))  # без парной ссылки — тихо


async def test_tools_link_keeps_project_own_dir(tmp_path):
    tools, proj = _mk_dirs(tmp_path)
    own = proj / ".claude"
    own.mkdir()
    (own / "settings.json").write_text("{}", encoding="utf-8")
    note = await link_tools_for_cwd(str(tools), str(proj))
    assert "своя .claude" in note
    await unlink_tools_for_cwd(str(tools), str(proj))
    assert (own / "settings.json").exists(), "своя папка проекта не трогается"


async def test_runner_links_tools_for_cwd_and_cleans_up(tmp_path):
    @dataclass
    class _Opts:
        cwd: str = ""

    class _Sdk:
        ClaudeAgentOptions = _Opts

    tools, proj = _mk_dirs(tmp_path)
    runner = ar.ClaudeCodeRunner(sdk_module=_Sdk())
    seen: dict[str, bool] = {}

    async def fake_run(req, prompt, opts_cls, fields):
        seen["linked"] = (proj / ".claude").is_symlink()
        return ar.RunReport(status="success", summary_md="ok")

    runner._run = fake_run
    events: list[tuple[str, str | None]] = []

    async def on_event(kind, text=None, data=None):
        events.append((kind, text))

    report = await runner.run(
        ar.RunRequest(
            task_code="AH-1",
            context_md="c",
            agent_dir=str(tools),
            cwd_path=str(proj),
            on_event=on_event,
        )
    )
    assert report.status == "success"
    assert seen["linked"] is True
    assert not (proj / ".claude").exists() and not (proj / ".claude").is_symlink()
    assert any(k == "system" and "папка инструментов" in (t or "") for k, t in events)


async def test_registry_md_includes_commands(session, tmp_path):
    from daemon.scheduler.support import SupportMixin

    tools = tmp_path / "tools"
    (tools / "commands").mkdir(parents=True)
    (tools / "commands" / "fnr-x.md").write_text(
        "---\ndescription: d\n---\nТело команды", encoding="utf-8"
    )
    (tools / "skills" / "sk").mkdir(parents=True)
    (tools / "skills" / "sk" / "SKILL.md").write_text(
        "---\nname: sk\n---\nТело скилла", encoding="utf-8"
    )
    session.add(AppSetting(key="agents.tools_dir", value=str(tools)))
    session.add(
        ToolArtifact(
            kind="command", name="fnr-x", rel_path="commands/fnr-x.md", content_hash="0" * 64
        )
    )
    session.add(
        ToolArtifact(kind="skill", name="sk", rel_path="skills/sk/SKILL.md", content_hash="0" * 64)
    )
    await session.commit()
    try:
        out = await SupportMixin()._registry_skills_md(session, ["fnr-x", "sk", "ghost"])
    finally:
        await session.execute(sa.delete(ToolArtifact).where(ToolArtifact.name.in_(("fnr-x", "sk"))))
        await session.execute(sa.delete(AppSetting).where(AppSetting.key == "agents.tools_dir"))
        await session.commit()
    assert out[0].startswith("## Команда: fnr-x") and "Тело команды" in out[0]
    assert out[1].startswith("## Скилл: sk") and "Тело скилла" in out[1]
    assert "ghost" in out[2] and "не найден" in out[2]
