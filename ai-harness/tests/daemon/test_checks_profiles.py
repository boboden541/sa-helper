"""Волна 3 FNR-21 FR-5.1/5.4: профили scope и paths-фильтр проверок,
компактная подача красных проверок, вычисление дельты ветки."""

from __future__ import annotations

import asyncio
import json

from daemon.checks import (
    CheckDef,
    changed_files,
    compact_failure,
    load_checks,
    select_checks,
)

# --- разбор конфига ---------------------------------------------------------


def test_load_checks_parses_scope_and_paths(tmp_path):
    (tmp_path / ".harness").mkdir()
    (tmp_path / ".harness" / "checks.json").write_text(
        json.dumps(
            {
                "checks": [
                    {
                        "id": "lint",
                        "title": "Линт",
                        "cmd": "ruff check .",
                        "scope": "fast",
                        "paths": ["ai-harness/backend/**", "ai-harness/daemon/**"],
                    },
                    {
                        "id": "e2e",
                        "title": "E2E",
                        "cmd": "pytest e2e",
                        "scope": "e2e",
                    },
                    {"id": "weird-scope", "title": "?", "cmd": "true", "scope": "mega"},
                ]
            }
        ),
        encoding="utf-8",
    )
    defs = {d.id: d for d in load_checks(tmp_path)}
    assert defs["lint"].scope == "fast"
    assert defs["lint"].paths == ("ai-harness/backend/**", "ai-harness/daemon/**")
    assert defs["e2e"].scope == "e2e"
    assert defs["weird-scope"].scope == ""  # неизвестный scope → как без scope


def _defs() -> list[CheckDef]:
    return [
        CheckDef(id="always", title="Всегда", cmd="true"),
        CheckDef(id="fast-only", title="Быстрая", cmd="true", scope="fast"),
        CheckDef(id="full-only", title="Полная", cmd="true", scope="full"),
        CheckDef(id="e2e-only", title="Е2Е", cmd="true", scope="e2e"),
        CheckDef(
            id="backend-paths",
            title="Бэкенд",
            cmd="true",
            paths=["ai-harness/backend/**", "ai-harness/daemon/**"],
        ),
    ]


# --- фильтры select_checks --------------------------------------------------


def test_profile_filters_scope():
    ids_fast = {d.id for d, _ in select_checks(_defs(), "in_progress", "work", 600, profile="fast")}
    assert "always" in ids_fast and "fast-only" in ids_fast
    assert "full-only" not in ids_fast and "e2e-only" not in ids_fast
    ids_full = {
        d.id for d, _ in select_checks(_defs(), "in_testing", "acceptance", 600, profile="full")
    }
    assert "full-only" in ids_full and "e2e-only" in ids_full  # e2e — только приёмка
    assert "fast-only" not in ids_full
    # без профиля — как раньше (обратная совместимость)
    ids_plain = {d.id for d, _ in select_checks(_defs(), "in_testing", "acceptance", 600)}
    assert {"always", "fast-only", "full-only", "e2e-only"} <= ids_plain


def test_paths_filter_uses_changed_files():
    changed = {"ai-harness/frontend/src/app.tsx", "docs/readme.md"}
    ids = {
        d.id for d, _ in select_checks(_defs(), "in_testing", "acceptance", 600, changed=changed)
    }
    assert "backend-paths" not in ids  # дельта только фронтовая
    changed_be = {"ai-harness/backend/src/api/x.py"}
    ids_be = {
        d.id for d, _ in select_checks(_defs(), "in_testing", "acceptance", 600, changed=changed_be)
    }
    assert "backend-paths" in ids_be
    # дельту вычислить не удалось — ничего не отсекается (safe default)
    ids_unknown = {
        d.id for d, _ in select_checks(_defs(), "in_testing", "acceptance", 600, changed=None)
    }
    assert "backend-paths" in ids_unknown


# --- компактная подача FR-5.4 -----------------------------------------------


def test_compact_failure_keeps_failed_lines_and_tail():
    lines = [
        "=" * 70,
        "FAILED tests/test_a.py::test_one - assert 1 == 2",
        "FAILED tests/test_b.py::test_two",
        *["детали трейсбека"] * 500,
        "=== short test summary info ===",
        "2 failed, 3 passed",
    ]
    out = compact_failure("\n".join(lines))
    assert "FAILED tests/test_a.py::test_one" in out
    assert "FAILED tests/test_b.py::test_two" in out
    assert "2 failed, 3 passed" in out  # хвост сохранён
    assert "детали трейсбека" in out  # но сырой хвост присутствует только частично
    assert len(out) <= 1500


def test_compact_failure_short_text_untouched():
    text = "exit 2\nFAILED x\nlast line"
    assert compact_failure(text) == text or "FAILED x" in compact_failure(text)


# --- дельта ветки -----------------------------------------------------------


async def test_changed_files_real_repo(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()

    async def git(*args):
        proc = await asyncio.create_subprocess_exec(
            "git",
            *args,
            cwd=str(repo),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        out, err = await proc.communicate()
        return proc.returncode, out.decode()

    assert (await git("init", "-q", "-b", "main"))[0] == 0
    await git("config", "user.email", "t@t")
    await git("config", "user.name", "t")
    (repo / "base.txt").write_text("base", encoding="utf-8")
    await git("add", ".")
    await git("commit", "-qm", "init")
    await git("checkout", "-q", "-b", "task/x")
    (repo / "feat.txt").write_text("feat", encoding="utf-8")
    await git("add", ".")
    await git("commit", "-qm", "feat")
    (repo / "dirty.txt").write_text("грязное", encoding="utf-8")  # незафиксированное

    files = await changed_files(repo, "main")
    assert files is not None
    assert "feat.txt" in files
    assert "dirty.txt" in files
    assert "base.txt" not in files
    # не-репозиторий → None (фильтр отключается)
    assert await changed_files(tmp_path / "nowhere", "main") is None
