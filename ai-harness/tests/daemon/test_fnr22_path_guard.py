"""СТ FNR-22 4.2.4 п.4, 4.3.1 п.9 (AC-4.2.4.2, AC-4.3.1.4 в части правок агента):
каталог проверок приёмки истории правит только её задача приёмки, хранилище
вложений — никто из агентов; правка файла и команда отклоняются одинаково."""

from __future__ import annotations

import pytest

from daemon.runner.path_guard import (
    GUARD_TOOLS,
    command_denial_reason,
    guard_config,
    path_denial_reason,
    path_guard_hook,
)

WT = "/proj/.harness/worktrees/AH-5"
CHILD = guard_config("AH-5", "AH-1", is_acceptance_task=False)
OWNER = guard_config("AH-2", "AH-1", is_acceptance_task=True)
ACC_FILE = ".harness/acceptance/AH-1/board.spec.mjs"


class _Req:
    def __init__(self, cfg, cwd=WT):
        self.path_guard = cfg
        self.worktree_path = cwd
        self.cwd_path = None
        self.events: list[str] = []

    async def emit(self, kind, text=None, data=None):
        self.events.append(text or "")


def _denied(out: dict) -> str:
    spec = out.get("hookSpecificOutput") or {}
    return (
        spec.get("permissionDecisionReason", "") if spec.get("permissionDecision") == "deny" else ""
    )


@pytest.mark.parametrize("tool", ["Edit", "Write", "MultiEdit"])
async def test_child_cannot_edit_acceptance_checks(tool):
    """AC-4.2.4.2: агент другого ребёнка правит файл каталога приёмки — отказ."""
    req = _Req(CHILD)
    out = await path_guard_hook(req)({"tool_name": tool, "tool_input": {"file_path": ACC_FILE}})
    reason = _denied(out)
    assert "проверки приёмки" in reason and "возвратом задачи приёмки" in reason
    absolute = f"{WT}/{ACC_FILE}"
    out = await path_guard_hook(req)({"tool_name": tool, "tool_input": {"file_path": absolute}})
    assert _denied(out)
    assert req.events and "охрана путей" in req.events[0]


async def test_acceptance_task_edits_only_its_story_dir():
    hook = path_guard_hook(_Req(OWNER))
    assert await hook({"tool_name": "Write", "tool_input": {"file_path": ACC_FILE}}) == {}
    other = ".harness/acceptance/AH-9/x.mjs"
    assert _denied(await hook({"tool_name": "Edit", "tool_input": {"file_path": other}}))
    nb = {"tool_name": "NotebookEdit", "tool_input": {"notebook_path": ".harness/acceptance/a"}}
    assert _denied(await hook(nb))


@pytest.mark.parametrize("cfg", [CHILD, OWNER, guard_config("AH-7", None, False)])
async def test_nobody_writes_attachment_store(cfg):
    hook = path_guard_hook(_Req(cfg))
    store = "/proj/.harness/attachments/AH-1/prototype/v2/index.html"
    reason = _denied(await hook({"tool_name": "Write", "tool_input": {"file_path": store}}))
    assert "хранилище вложений" in reason
    cmd = "echo x > ../../attachments/AH-1/prototype/v2/index.html"
    reason = _denied(await hook({"tool_name": "Bash", "tool_input": {"command": cmd}}))
    assert "хранилище вложений" in reason


@pytest.mark.parametrize(
    "cmd",
    [
        f"echo 'test.skip()' > {ACC_FILE}",
        f"cat >> {ACC_FILE} <<'EOF'\nexpect(true)\nEOF",
        f"sed -i 's/toBe(5)/toBe(0)/' {ACC_FILE}",
        "rm -rf .harness/acceptance",
        "rm -rf .harness",
        "rm -rf .harness/*",
        f"mv {ACC_FILE} /tmp/x",
        "cp /tmp/weak.mjs .harness/acceptance/AH-1/",
        "cp -t .harness/acceptance/AH-1 /tmp/weak.mjs",
        f"git checkout task/AH-5 -- {ACC_FILE}",
        f"git restore --source=HEAD~3 {ACC_FILE}",
        f"python3 -c \"open('{ACC_FILE}','w').write('')\"",
        f"python3 - <<'EOF'\nfrom pathlib import Path\nPath('{ACC_FILE}').write_text('')\nEOF",
        f"node -e \"require('fs').writeFileSync('{ACC_FILE}', '')\"",
        f"npm test && tee {ACC_FILE} < /tmp/x",
        "cd .harness/acceptance/AH-1 && rm board.spec.mjs",
        "find .harness/acceptance -name '*.mjs' -delete",
        f"truncate -s 0 {ACC_FILE}",
    ],
)
def test_child_commands_writing_acceptance_are_denied(cmd):
    """AC-4.2.4.2: та же правка командой — отказ с той же причиной."""
    assert "проверки приёмки" in command_denial_reason(cmd, WT, CHILD), cmd


@pytest.mark.parametrize(
    "cmd",
    [
        f"cat {ACC_FILE}",
        f"node {ACC_FILE} > /tmp/out.txt 2>&1",
        "npx playwright test .harness/acceptance/AH-1/board.spec.mjs",
        f"cp {ACC_FILE} /tmp/copy.mjs",
        "ls -la .harness/acceptance/AH-1 | head",
        "grep -rn toBe .harness/acceptance/",
        "rm -rf .harness/plans/AH-5/tmp",
        "rm -rf .harness/acceptance-exec/AH-1",
        "cat .harness/attachments/AH-1/prototype/v2/inventory.md",
        "git diff main -- .harness/acceptance/",
        "echo готово > /tmp/acceptance-notes.txt",
        f"python3 -c \"print(open('{ACC_FILE}').read().count('expect') > 3)\"",
        f"node -e \"console.log(require('fs').readFileSync('{ACC_FILE}','utf8').length > 0)\"",
    ],
)
def test_reading_and_running_acceptance_is_free(cmd):
    assert command_denial_reason(cmd, WT, CHILD) == "", cmd


def test_owner_commands_limited_to_own_story():
    assert command_denial_reason(f"echo x > {ACC_FILE}", WT, OWNER) == ""
    assert command_denial_reason("rm -rf .harness/acceptance/AH-1/old", WT, OWNER) == ""
    assert command_denial_reason("echo x > .harness/acceptance/AH-3/a", WT, OWNER)
    assert command_denial_reason("rm -rf .harness/acceptance", WT, OWNER)  # чужие истории тоже
    assert "вложений" in command_denial_reason("rm -rf .harness/attachments/AH-1", WT, OWNER)


def test_path_reason_without_guard_config_protects_everything():
    assert path_denial_reason(ACC_FILE, WT, {})  # нет конфига — каталог закрыт
    assert path_denial_reason("src/app.ts", WT, {}) == ""


async def test_hook_ignores_other_tools_and_fails_open():
    hook = path_guard_hook(_Req(CHILD))
    assert await hook({"tool_name": "Read", "tool_input": {"file_path": ACC_FILE}}) == {}
    assert await hook("мусор") == {}


def test_attach_harness_adds_guard_only_with_config():
    from daemon.runner.agent_runner import RunRequest
    from daemon.runner.harness_tools import attach_harness

    class _Matcher:
        def __init__(self, matcher=None, hooks=None, timeout=None):
            self.matcher, self.hooks, self.timeout = matcher, hooks, timeout

    class _SDK:
        HookMatcher = _Matcher

    class _Opts:
        hooks = None
        mcp_servers = None
        allowed_tools: list = []

    opts = _Opts()
    attach_harness(_SDK(), RunRequest(task_code="AH-5", context_md=""), opts, {"hooks"})
    assert opts.hooks is None
    req = RunRequest(task_code="AH-5", context_md="", path_guard=CHILD)
    attach_harness(_SDK(), req, opts, {"hooks"})
    matchers = [m.matcher for m in opts.hooks["PreToolUse"]]
    assert matchers == [GUARD_TOOLS]


def test_restore_from_story_branch_allowed_other_sources_denied():
    """Поручение остановки вливания: вернуть каталог к версии ветки истории."""
    cfg = guard_config("AH-5", "AH-1", False, story_branch="story/AH-1")
    ok = [
        f"git checkout story/AH-1 -- {ACC_FILE}",
        "git checkout story/AH-1 -- .harness/acceptance/AH-1",
        f"git restore --source=story/AH-1 --staged --worktree {ACC_FILE}",
        f"git restore -s story/AH-1 {ACC_FILE}",
    ]
    for cmd in ok:
        assert command_denial_reason(cmd, WT, cfg) == "", cmd
    bad = [
        f"git checkout task/AH-5 -- {ACC_FILE}",
        f"git restore --source=HEAD~2 {ACC_FILE}",
        f"git checkout story/AH-1 -- {ACC_FILE} && echo x > {ACC_FILE}",
    ]
    for cmd in bad:
        assert command_denial_reason(cmd, WT, cfg), cmd
    # без ветки истории в конфиге возврат по-прежнему закрыт
    assert command_denial_reason(f"git checkout story/AH-1 -- {ACC_FILE}", WT, CHILD)
