"""СТ FNR-22 4.2.4 (Т9): проверки приёмки истории — декларация из ветки истории,
исполнение из её версии (AC-4.2.4.3), отказ вливания с правкой каталога
(AC-4.2.4.3), покрытие критериев (AC-4.2.4.4), назначение задачи приёмки."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from daemon.acceptance import (
    ACC_ID_PREFIX,
    bind_dir,
    checks_for_child,
    coverage_gaps,
    export_dir,
    load_story_acceptance_checks,
    parse_story_acceptance,
    read_story_acceptance,
    story_criteria_numbers,
)
from daemon.checks import NO_REUSE_SCOPES, run_check, select_checks
from daemon.scheduler.acceptance_routing import route_agents

STORY = "story/AH-1"
ACC = ".harness/acceptance/AH-1"
STORY_MD = """# Редизайн

## Критерии приёмки
1. Доска показывает колонки.
2. Карточка открывается.
3. Пауза конвейера видна плашкой.

## Разрешённые отклонения
- нет
"""


def _git(cwd: Path, *args: str) -> str:
    res = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    assert res.returncode == 0, (args, res.stderr)
    return res.stdout


def _commit_all(cwd: Path, msg: str) -> None:
    _git(cwd, "add", "-A")
    _git(cwd, "commit", "-qm", msg)


def _decl(manual_reason: str = "нужен живой провайдер") -> dict:
    return {
        "checks": [
            {
                "id": "board",
                "title": "Доска",
                "cmd": "sh {acceptance}/board.sh",
                "criterion": "AC истории 1",
            },
            {
                "id": "card",
                "title": "Карточка",
                "cmd": "sh .harness/acceptance/AH-1/card.sh",
                "tasks": ["AH-3"],
            },
            {
                "id": "pack",
                "title": "Пакет",
                "cmd": "true",
                "scope": "story",
                "criterion": "AC истории 2",
            },
        ],
        "manual": [{"criterion": "AC истории 3", "reason": manual_reason}],
    }


def _repo(tmp_path: Path) -> Path:
    """main → ветка истории с проверками приёмки (строгий сценарий) → ветка
    ребёнка, ослабившего сценарий в своей копии."""
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.email", "t@t")
    _git(root, "config", "user.name", "t")
    (root / ".gitignore").write_text(".harness/*\n!.harness/acceptance/\n", encoding="utf-8")
    (root / "app.txt").write_text("app\n", encoding="utf-8")
    _commit_all(root, "base")
    _git(root, "checkout", "-qb", STORY)
    (root / ACC).mkdir(parents=True)
    (root / ACC / "checks.json").write_text(json.dumps(_decl()), encoding="utf-8")
    (root / ACC / "board.sh").write_text("echo строгая проверка; exit 1\n", encoding="utf-8")
    (root / ACC / "card.sh").write_text("exit 0\n", encoding="utf-8")
    _commit_all(root, "AH-2: проверки приёмки")
    _git(root, "checkout", "-qb", "task/AH-3")
    (root / ACC / "board.sh").write_text("exit 0\n", encoding="utf-8")
    _commit_all(root, "AH-3: «починил» проверку")
    _git(root, "checkout", "-q", "main")
    return root


def test_parse_prefixes_ids_and_keeps_criteria():
    spec = parse_story_acceptance("AH-1", json.dumps(_decl()))
    ids = [d.id for d in spec.checks]
    assert ids == ["acc-board", "acc-card", "acc-pack"]
    assert all(i.startswith(ACC_ID_PREFIX) for i in ids)
    assert spec.criteria["acc-board"] == "AC истории 1"
    assert spec.tasks["acc-card"] == ("AH-3",)
    assert [d.scope for d in spec.checks] == ["acceptance", "acceptance", "story"]
    assert spec.manual[0].criterion == "AC истории 3"


def test_child_gets_checks_of_its_criteria_only():
    spec = parse_story_acceptance("AH-1", json.dumps(_decl()))
    mine = checks_for_child(spec, "AH-3", "Экран доски. Закрывает AC истории 1.")
    assert [d.id for d in mine] == ["acc-board", "acc-card"]  # критерий + поле tasks
    assert checks_for_child(spec, "AH-4", "AC истории 11") == []  # 11 ≠ 1
    assert checks_for_child(spec, "AH-4", "AC истории 2") == []  # область story — не детям


def test_acceptance_scope_runs_on_acceptance_stage_and_is_never_reused():
    spec = parse_story_acceptance("AH-1", json.dumps(_decl()))
    board = [d for d in spec.checks if d.id == "acc-board"]
    assert select_checks(board, "in_progress", "work", 600, profile="fast") == []
    assert len(select_checks(board, "in_testing", "acceptance", 600, profile="full")) == 1
    assert "acceptance" in NO_REUSE_SCOPES


async def test_weakened_scenario_in_child_branch_runs_story_version(tmp_path):
    """AC-4.2.4.3: ребёнок ослабил сценарий в своей ветке — исполняется версия
    из ветки истории (выгрузка каталога), проверка остаётся красной."""
    root = _repo(tmp_path)
    child_wt = tmp_path / "child-wt"
    _git(root, "worktree", "add", "-q", str(child_wt), "task/AH-3")
    assert "exit 0" in (child_wt / ACC / "board.sh").read_text(encoding="utf-8")
    spec = await read_story_acceptance(root, "AH-1", STORY)
    defs = checks_for_child(spec, "AH-3", "AC истории 1")
    exec_dir = await export_dir(root, "AH-1", STORY, child_wt)
    assert exec_dir == child_wt / ".harness/acceptance-exec/AH-1"
    assert "exit 1" in (exec_dir / "board.sh").read_text(encoding="utf-8")
    outcomes = [await run_check(d, child_wt, 30) for d in bind_dir(defs, "AH-1", str(exec_dir))]
    by_id = {o.check: o for o in outcomes}
    assert not by_id["acc-board"].passed and "строгая проверка" in by_id["acc-board"].detail
    assert by_id["acc-card"].passed  # путь .harness/acceptance/AH-1 тоже переадресован
    # выгрузка пересоздаётся: правка агента в ней не переживает следующий прогон
    (exec_dir / "board.sh").write_text("exit 0\n", encoding="utf-8")
    again = await export_dir(root, "AH-1", STORY, child_wt)
    assert "exit 1" in (again / "board.sh").read_text(encoding="utf-8")
    assert "acceptance-exec" not in _git(child_wt, "status", "--porcelain")  # не в git


async def test_story_package_api_binds_story_worktree_dir(tmp_path):
    root = _repo(tmp_path)
    defs = await load_story_acceptance_checks(root, "AH-1", STORY)
    assert {d.id for d in defs} == {"acc-board", "acc-card", "acc-pack"}
    board = next(d for d in defs if d.id == "acc-board")
    assert board.cmd == "sh {cwd}/.harness/acceptance/AH-1/board.sh"
    assert await load_story_acceptance_checks(root, "AH-9", STORY) == []
    assert await read_story_acceptance(root, "AH-1", "main") is None


def test_coverage_requires_check_or_justified_manual():
    """AC-4.2.4.4: каждый критерий истории — проверка или «ручной (ПСИ)» с обоснованием."""
    assert story_criteria_numbers(STORY_MD) == ["1", "2", "3"]
    spec = parse_story_acceptance("AH-1", json.dumps(_decl()))
    assert coverage_gaps(STORY_MD, spec) == []
    weak = parse_story_acceptance("AH-1", json.dumps(_decl(manual_reason="")))
    gaps = coverage_gaps(STORY_MD, weak)
    assert any("без обоснования" in g for g in gaps)
    assert any(g.startswith("AC истории 3") for g in gaps)
    assert coverage_gaps(STORY_MD, None) == [
        f"AC истории {n}: нет проверки и нет пометки «ручной (ПСИ)»" for n in (1, 2, 3)
    ]
    assert coverage_gaps("История без раздела критериев", None) == []


async def test_merge_changing_acceptance_dir_is_rejected(tmp_path):
    """AC-4.2.4.3: вливание ребёнка с изменением каталога приёмки отклонено;
    принесённое догоном из ветки истории правкой ребёнка не считается."""
    from infrastructure.git.frozen_paths import FrozenPathChange
    from infrastructure.git.merge_guard import MergeGuardConfig
    from infrastructure.git.worktree import merge_into_branch

    root = _repo(tmp_path)
    story_wt = root / ".harness" / "worktrees" / "AH-1"
    _git(root, "worktree", "add", "-q", str(story_wt), STORY)
    frozen = MergeGuardConfig(frozen_paths=(".harness/acceptance/",))
    with pytest.raises(FrozenPathChange) as err:
        await merge_into_branch(str(root), "AH-3", STORY, "AH-1", guard=frozen)
    assert err.value.files == [f"{ACC}/board.sh"]
    assert err.value.note.startswith("Вливание остановлено:")
    assert f"git checkout {STORY} -- <путь>" in err.value.note
    assert "exit 1" in (story_wt / ACC / "board.sh").read_text(encoding="utf-8")
    # ребёнок, который только подтянул историю и правил своё, вливается
    _git(root, "checkout", "-qb", "task/AH-4", "main")
    (root / "screen.txt").write_text("экран\n", encoding="utf-8")
    _commit_all(root, "AH-4: экран")
    _git(root, "merge", "-q", "--no-ff", "-m", "sync", STORY)
    _git(root, "checkout", "-q", "main")
    info = await merge_into_branch(str(root), "AH-4", STORY, "AH-1", guard=frozen)
    assert info["merge_commit"]


def test_route_agents_keeps_preparer_for_acceptance_tasks_only():
    rows = [("dev", "replacement", 0), ("prep", "replacement", 1)]
    acc = {"prep"}
    assert route_agents(rows, True, acc) == [("prep", "replacement", 1)]
    assert route_agents(rows, False, acc) == [("dev", "replacement", 0)]
    assert route_agents([("rev", "parallel", 0)], True, acc) == [("rev", "parallel", 0)]
    assert route_agents(rows, True, set()) == rows
    assert route_agents(None, True, acc) == []


def test_seed_has_preparer_profile_in_matrix():
    from db.seeds.seed_dev import AGENT_SKILLS, DEFAULT_MATRIX, PRESET_AGENTS

    assert "Подготовщик приёмки" in {name for name, _ in PRESET_AGENTS}
    assert AGENT_SKILLS["Подготовщик приёмки"] == ["acceptance-preparation"]
    assert ("in_progress", "Подготовщик приёмки", "replacement") in DEFAULT_MATRIX["common_task"]
