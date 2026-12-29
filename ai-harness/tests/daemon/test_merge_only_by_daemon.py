"""В ветку истории вливает только демон — после VERIFIED и пакета приёмки истории.

29.12.2026: тестировщик AH-488 и подготовщик AH-496 по методологии сами влили свои
ветки (`git -C <копия истории> merge`) ещё до пакета перед вливанием — охрана от
регрессий истории обходилась у каждого ребёнка. Указание снято из методологий, а
охрана путей отклоняет git-команды, меняющие состояние чужой рабочей копии."""

from __future__ import annotations

from pathlib import Path

import pytest

from daemon.runner.path_guard import command_denial_reason, guard_config, path_guard_hook
from tests.daemon.test_fnr22_path_guard import _denied, _Req

ROOT = "/proj"
OWN = f"{ROOT}/.harness/worktrees/AH-5"
STORY = f"{ROOT}/.harness/worktrees/AH-1"
CFG = guard_config("AH-5", "AH-1", is_acceptance_task=False, story_branch="story/AH-1-x")


@pytest.mark.parametrize(
    "cmd",
    [
        f"git -C {STORY} merge --no-ff task/AH-5 -m 'Merge task/AH-5'",
        "cd ../AH-1 && git merge task/AH-5",
        f"git -C {STORY} merge --abort",
        f"git -C {STORY} commit -am wip",
        f"git -C {ROOT}/.harness/worktrees/AH-7 reset --hard HEAD~1",
        f"git --work-tree={STORY} checkout -- a.txt",
        f"git -C {STORY} cherry-pick abc123",
        f"env GIT_EDITOR=true git -C {STORY} rebase story/AH-1-x",
    ],
)
def test_git_writes_in_foreign_copy_are_denied(cmd):
    reason = command_denial_reason(cmd, OWN, CFG)
    assert "чужая рабочая копия" in reason and "вливает только демон" in reason


@pytest.mark.parametrize(
    "cmd",
    [
        f"git -C {STORY} log --oneline -3",
        f"git -C {STORY} status --short",
        f"git -C {STORY} diff task/AH-5 --stat",
        f"git -C {STORY} branch --show-current",
        "git merge story/AH-1-x",  # синхронизация своей ветки с родительской
        "git commit -m 'своя работа'",
        f"git -C {OWN} commit -m 'своя копия явно'",
        "git log --oneline story/AH-1-x",
    ],
)
def test_reading_foreign_copy_and_own_work_are_free(cmd):
    assert command_denial_reason(cmd, OWN, CFG) == ""


def test_own_copy_named_differently_is_own():
    """Тестировщик истории работает в QA-<код>: это его копия, не чужая."""
    qa = f"{ROOT}/.harness/worktrees/QA-AH-1"
    assert command_denial_reason("git commit -m x", qa, guard_config("AH-1", None, False)) == ""


def test_run_without_worktree_cannot_merge_into_story_copy():
    cmd = "git -C .harness/worktrees/AH-1 merge task/AH-5"
    assert "чужая рабочая копия" in command_denial_reason(cmd, ROOT, CFG)


async def test_hook_denies_self_merge():
    req = _Req(CFG, cwd=OWN)
    hook = path_guard_hook(req)
    cmd = f"git -C {STORY} merge --no-ff task/AH-5"
    out = await hook({"tool_name": "Bash", "tool_input": {"command": cmd}})
    assert "вливает только демон" in _denied(out)
    assert req.events and req.events[0].startswith("охрана путей:")


def test_methodologies_no_longer_tell_agents_to_merge():
    root = Path(__file__).resolve().parents[3]
    skills = root / ".claude" / "skills"
    if not skills.is_dir():
        pytest.skip("навыки лежат вне репозитория ai-harness")
    for name in ("qa-methodology", "developer-methodology", "harness-contract"):
        text = (skills / name / "SKILL.md").read_text(encoding="utf-8")
        assert "merge --no-ff task/" not in text, name
        assert "вливает только демон" in text, name
