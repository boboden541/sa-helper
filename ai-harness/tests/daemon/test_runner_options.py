"""«Мост»: опции раннера агента — совместимость версий SDK
и подключение папки инструментов (27.10.2026)."""

from __future__ import annotations

from pathlib import Path

import pytest

from daemon.runner.agent_runner import RunRequest, _link_agent_dir, _options_kwargs


def _req(**kw) -> RunRequest:
    return RunRequest(task_code="AH-1", context_md="c", persona="Тестер — роль", **kw)


def test_options_new_sdk_keeps_all():
    fields = {
        "cwd",
        "allowed_tools",
        "permission_mode",
        "max_turns",
        "model",
        "mcp_servers",
        "setting_sources",
    }
    kw = _options_kwargs(
        _req(model="m1", mcp_servers={"g": {"url": "http://x"}}, agent_dir="/tmp/agents"), fields
    )
    assert kw["model"] == "m1"
    assert kw["mcp_servers"] == {"g": {"url": "http://x"}}
    assert kw["setting_sources"] == ["project"]
    assert kw["permission_mode"] == "acceptEdits"


def test_options_old_sdk_drops_unknown():
    """Старый SDK без model/setting_sources — новые опции тихо отбрасываются, прогон не падает."""
    kw = _options_kwargs(
        _req(model="m1", agent_dir="/tmp/agents"),
        {"cwd", "allowed_tools", "permission_mode", "max_turns"},
    )
    assert set(kw) == {"cwd", "allowed_tools", "permission_mode", "max_turns"}


def test_link_agent_dir(tmp_path: Path):
    src = tmp_path / "claude"
    (src / "skills").mkdir(parents=True)
    (src / "skills" / "SKILL.md").write_text("# навык", encoding="utf-8")
    wt = tmp_path / "wt"
    wt.mkdir()
    mode = _link_agent_dir(str(src), wt)
    link = wt / ".claude"
    assert link.is_symlink()
    assert (link / "skills" / "SKILL.md").read_text(encoding="utf-8") == "# навык"
    assert mode == "симлинк"
    # живое отслеживание: правка источника видна агенту без пересоздания
    (src / "skills" / "SKILL.md").write_text("# навык v2", encoding="utf-8")
    assert (link / "skills" / "SKILL.md").read_text(encoding="utf-8") == "# навык v2"


def test_link_replaces_old_copy(tmp_path: Path):
    src = tmp_path / "claude"
    src.mkdir()
    (src / "a.md").write_text("x", encoding="utf-8")
    wt = tmp_path / "wt"
    wt.mkdir()
    (wt / ".claude").mkdir()
    (wt / ".claude" / "old.md").write_text("копия от прежней версии", encoding="utf-8")
    _link_agent_dir(str(src), wt)
    assert (wt / ".claude").is_symlink()
    assert not (wt / ".claude" / "old.md").exists()


def test_exclude_written_for_worktree(tmp_path: Path):
    """В linked worktree .git — файл «gitdir: …»; git читает только ОБЩИЙ
    info/exclude (commondir), и шаблон «/.claude» ловит саму ссылку."""
    src = tmp_path / "claude"
    src.mkdir()
    wt = tmp_path / "wt"
    wt.mkdir()
    gitdir = tmp_path / "main" / ".git" / "worktrees" / "wt1"
    gitdir.mkdir(parents=True)
    (wt / ".git").write_text(f"gitdir: {gitdir}\n", encoding="utf-8")
    (gitdir / "commondir").write_text("../..\n", encoding="utf-8")
    _link_agent_dir(str(src), wt)
    lines = (tmp_path / "main" / ".git" / "info" / "exclude").read_text(encoding="utf-8")
    assert "/.claude" in lines.splitlines() and "!/.claude/" in lines.splitlines()


def test_build_prompt_with_skills():
    from daemon.runner.agent_runner import _build_prompt

    req = _req(
        skills=("reviewer-methodology", "qa-methodology"), skills_md=("Тело reviewer", "Тело qa")
    )
    prompt = _build_prompt(req)
    # скилл-первый запуск: первый скилл — вызовом первой строкой
    assert "/reviewer-methodology" in prompt
    assert prompt.index("/reviewer-methodology") < prompt.index("# Контекст задачи")
    # первый скилл текстом НЕ дублируется; второй — только именем,
    # тело грузится нативно через Skill-инструмент (оптимизация 22.12)
    assert "Тело reviewer" not in prompt
    assert "Тело qa" not in prompt
    assert "Skill-инструмент" in prompt
    assert "summary_md" in prompt  # контракт отчёта на месте


def test_build_prompt_skills_without_names_fallback():
    """Прогон без имён скиллов (legacy-путь) — скиллы текстом, как раньше."""
    from daemon.runner.agent_runner import _build_prompt

    req = _req(skills_md=("Тело скилла",))
    prompt = _build_prompt(req)
    assert "Тело скилла" in prompt
    assert "Подключённые скиллы (реестр инструментов)" in prompt
    assert "summary_md" in prompt


def test_build_prompt_without_skills():
    from daemon.runner.agent_runner import _build_prompt

    prompt = _build_prompt(_req())
    assert "Подключённые скиллы" not in prompt
    assert "summary_md" in prompt


def test_options_raise_stream_buffer_for_screenshots():
    """Снимок визуальной сверки, прочитанный агентом, — сообщение потока больше
    1 МБ по умолчанию SDK; прогоны AH-488 падали «exceeded maximum buffer size»."""
    from daemon.runner.agent_runner import SDK_MAX_BUFFER

    kw = _options_kwargs(_req(), {"cwd", "allowed_tools", "max_buffer_size"})
    assert kw["max_buffer_size"] == SDK_MAX_BUFFER >= 16 * 1024 * 1024
    # SDK агентов — группа daemon, в CI её нет: проверка опции — где SDK установлен
    sdk = pytest.importorskip("claude_agent_sdk")
    full = _options_kwargs(_req(), set(sdk.ClaudeAgentOptions.__dataclass_fields__))
    sdk.ClaudeAgentOptions(**full)  # установленный SDK принимает опцию
    assert full["max_buffer_size"] == SDK_MAX_BUFFER
