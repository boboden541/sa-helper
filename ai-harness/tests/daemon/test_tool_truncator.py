"""Хук PostToolUse-трейнкатора (FNR-21 FR-8.1): срез «голова+маркер+хвост»,
spill-файл с полным выводом, метаданные для tool_result; чужие формы вывода
и ошибки хука не должны ничего ломать."""

from __future__ import annotations

from pathlib import Path

from daemon.runner.agent_runner import RunRequest
from daemon.runner.tool_truncator import output_truncator_hook, spill_name, truncate_text

RUN_ID = "11111111-1111-1111-1111-111111111111"


def _req(tmp_path: Path) -> RunRequest:
    req = RunRequest(task_code="TRUNC-1", context_md="")
    req.run_id = RUN_ID
    req.outputs_dir = str(tmp_path / "cont" / ".harness" / "run-outputs" / RUN_ID)
    req.outputs_agent_root = str(tmp_path / "cont")
    req.outputs_root_host = str(tmp_path / "host")
    req.tool_output_max_chars = 1000
    req.read_output_max_chars = 2000
    return req


def test_truncate_text_keeps_head_and_tail():
    text = "HEAD" + "x" * 10_000 + "TAIL"
    short = truncate_text(text, 1000, "/proj/.harness/run-outputs/r/1.log")
    assert short.startswith("HEAD")
    assert short.endswith("TAIL")
    assert "Вывод обрезан" in short
    assert "из 10_008 симв".replace("_", "") in short or f"из {len(text)} симв" in short
    assert "Read(offset, limit)" in short


def test_spill_name_safe():
    assert spill_name("toolu_01ABC-def_01") == "toolu_01ABC-def_01.log"
    weird = spill_name("../etc/passwd")
    assert weird.endswith(".log") and "/" not in weird and ".." not in weird
    assert not weird.startswith(".")


async def test_small_bash_untouched(tmp_path):
    hook = output_truncator_hook(_req(tmp_path))
    res = await hook(
        {"tool_name": "Bash", "tool_response": {"stdout": "ok", "interrupted": False}}, "t1"
    )
    assert res == {}


async def test_non_truncatable_tools_untouched(tmp_path):
    hook = output_truncator_hook(_req(tmp_path))
    assert await hook({"tool_name": "Edit", "tool_response": "x" * 9999}, "t2") == {}
    assert await hook({"tool_name": "TodoWrite", "tool_response": {"x": 1}}, "t3") == {}


async def test_bash_truncated_spill_and_meta(tmp_path):
    req = _req(tmp_path)
    hook = output_truncator_hook(req)
    big = "HEAD" + "x" * 5000 + "TAIL"
    res = await hook({"tool_name": "Bash", "tool_response": {"stdout": big}}, "toolu_abc")
    out = res["hookSpecificOutput"]
    assert out["hookEventName"] == "PostToolUse"
    short = out["updatedToolOutput"]["stdout"]
    assert short.startswith("HEAD") and short.endswith("TAIL")
    assert "Вывод обрезан" in short
    meta = req.truncation_meta["toolu_abc"]
    assert meta["truncated"] is True
    assert meta["original_chars"] == len(big)
    # spill-файл — в контейнерных координатах (outputs_dir), путь в БД — host
    spill = Path(req.outputs_dir) / spill_name("toolu_abc")
    assert spill.is_file() and spill.read_text(encoding="utf-8") == big
    assert meta["full_output_path"].startswith(str(tmp_path / "host"))
    assert str(Path(meta["full_output_path"]).name) == spill.name


async def test_mcp_single_text_truncated(tmp_path):
    req = _req(tmp_path)
    hook = output_truncator_hook(req)
    resp = {"content": [{"type": "text", "text": "A" * 3000}]}
    res = await hook({"tool_name": "mcp__harness__harness_check", "tool_response": resp}, "m1")
    updated = res["hookSpecificOutput"]["updatedToolOutput"]
    assert updated["content"][0]["text"].startswith("A")
    assert "Вывод обрезан" in updated["content"][0]["text"]


async def test_mcp_multi_content_untouched(tmp_path):
    hook = output_truncator_hook(_req(tmp_path))
    resp = {"content": [{"type": "text", "text": "A" * 3000}, {"type": "text", "text": "B"}]}
    assert await hook({"tool_name": "mcp__harness__x", "tool_response": resp}, "m2") == {}


async def test_read_limit_is_separate(tmp_path):
    hook = output_truncator_hook(_req(tmp_path))
    # 1500 символов: больше Bash-лимита (1000), но меньше Read-лимита (2000)
    assert await hook({"tool_name": "Read", "tool_response": "r" * 1500}, "r1") == {}
    res = await hook({"tool_name": "Read", "tool_response": "r" * 3000}, "r2")
    short = res["hookSpecificOutput"]["updatedToolOutput"]
    assert len(short) < 2600 and "Вывод обрезан" in short


async def test_broken_shapes_swallowed(tmp_path):
    hook = output_truncator_hook(_req(tmp_path))
    assert await hook({"tool_name": "Bash", "tool_response": {"stdout": 12345}}, "b1") == {}
    assert await hook({"tool_name": "Bash", "tool_response": {"content": "odd"}}, "b2") == {}
    assert await hook(None, "b3") == {}
    assert await hook({"tool_name": "Bash", "tool_response": None}, "b4") == {}
