"""Результат проверки списком случаев (решение владельца 30.12): cases.json и JUnit XML
из папки отчёта, полный вывод в log.txt, лимиты, доказательства только внутри папки,
код выхода — истина, ответ harness_check агенту с упавшими случаями."""

from __future__ import annotations

import json
import os
from pathlib import Path

from domain.verification.cases import failed_case_lines

from daemon import check_cases as cc
from daemon.checks import CheckDef, CheckOutcome, run_check
from daemon.scheduler.verification import _checks_payload
from daemon.visual.runner import KindContext

PYTEST_XML = """<?xml version="1.0" encoding="utf-8"?>
<testsuites><testsuite name="pytest" errors="0" failures="1" skipped="1" tests="3">
<testcase classname="tests.daemon.test_x" name="test_ok" time="0.01"/>
<testcase classname="tests.daemon.test_x" name="test_bad" time="0.02">
<failure message="AssertionError: assert 1 == 2">def test_bad():
&gt;       assert 1 == 2
E       AssertionError: assert 1 == 2</failure></testcase>
<testcase classname="tests.daemon.test_x" name="test_skip"><skipped message="нет node"/></testcase>
</testsuite></testsuites>"""

VITEST_XML = """<?xml version="1.0" encoding="UTF-8" ?>
<testsuites name="vitest tests" tests="2" failures="1" errors="0" time="0.5">
<testsuite name="src/tests/search.test.tsx" tests="2" failures="1">
<testcase classname="src/tests/search.test.tsx" name="поиск &gt; пустой результат" time="0.1">
<failure message="expected 'x' to be 'y'" type="AssertionError">AssertionError: x

- Expected
+ Received

Expected: "Ничего не найдено"
Received: ""
 ❯ src/tests/search.test.tsx:12:5</failure></testcase>
<testcase classname="src/tests/search.test.tsx" name="поиск &gt; группы" time="0.1"/>
</testsuite></testsuites>"""

PLAYWRIGHT_XML = """<?xml version="1.0" encoding="UTF-8"?>
<testsuites id="" name="" tests="1" failures="1" skipped="0" errors="0" time="5.1">
<testsuite name="board.spec.ts" timestamp="2026-12-30" hostname="chromium" tests="1" failures="1">
<testcase name="опись 29–30: отмена Ctrl+Z" classname="board.spec.ts" time="5.1">
<failure message="board.spec.ts:70:72 опись 29–30" type="FAILURE">
<![CDATA[Error: expect(locator).toContainText(expected) failed
Expected substring: "Ничего не найдено по «zzz»"
Received string:    ""]]>
</failure>
<system-out><![CDATA[
[[ATTACHMENT|shots/test-failed-1.png]]
[[ATTACHMENT|../../../../outside.png]]
]]></system-out>
</testcase></testsuite></testsuites>"""


def _ctx(root: Path) -> KindContext:
    return KindContext(task_code="AH-7", project_root=str(root))


def _run(root: Path) -> Path:
    return cc.run_dir(root, "AH-7", "unit")


def test_junit_pytest_vitest_playwright(tmp_path):
    run = _run(tmp_path)
    root = tmp_path.resolve()
    (run / "pytest.xml").write_text(PYTEST_XML, "utf-8")
    cases, total, failed = cc.read_cases(run, root)
    assert (total, failed) == (3, 1)
    assert cases[0]["title"] == "tests.daemon.test_x › test_bad" and cases[0]["passed"] is False
    assert "assert 1 == 2" in cases[0]["actual"] and cases[0]["expected"] == ""
    assert [c["passed"] for c in cases[1:]] == [True, None]

    run2 = cc.run_dir(tmp_path, "AH-7", "vitest")
    (run2 / "junit.xml").write_text(VITEST_XML, "utf-8")
    cases, total, failed = cc.read_cases(run2, root)
    assert (total, failed) == (2, 1)
    assert cases[0]["expected"] == '"Ничего не найдено"' and cases[0]["actual"] == '""'

    run3 = cc.run_dir(tmp_path, "AH-7", "pw")
    (run3 / "shots").mkdir()
    (run3 / "shots" / "test-failed-1.png").write_bytes(b"\x89PNG")
    (tmp_path / ".harness" / "reports" / "outside.png").write_bytes(b"\x89PNG")
    (run3 / "results.xml").write_text(PLAYWRIGHT_XML, "utf-8")
    cases, total, failed = cc.read_cases(run3, root)
    case = cases[0]
    assert case["expected"] == '"Ничего не найдено по «zzz»"' and case["actual"] == '""'
    assert case["evidence"] == [
        {"kind": "image", "path": str((run3 / "shots" / "test-failed-1.png").relative_to(root))}
    ]


def test_split_expected_strips_terminal_colors():
    exp, act = cc.split_expected("\x1b[31mExpected: 2\x1b[39m\nReceived: 3")
    assert (exp, act) == ("2", "3")
    assert cc.split_expected("AssertionError: assert 1 == 2") == (
        "",
        "AssertionError: assert 1 == 2",
    )


def test_ruff_junit_and_unsafe_xml(tmp_path):
    run = _run(tmp_path)
    (run / "ruff.xml").write_text(
        '<?xml version="1.0"?><testsuites><testsuite name="a.py">'
        '<testcase name="org.ruff.F401" classname="a" line="2">'
        '<failure message="`os` imported but unused">line 2, col 8</failure>'
        "</testcase></testsuite></testsuites>",
        "utf-8",
    )
    (run / "bomb.xml").write_text(
        '<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">]><testsuites>'
        '<testcase name="evil"/></testsuites>',
        "utf-8",
    )
    (run / "broken.xml").write_text("<testsuites><testcase", "utf-8")
    cases, total, failed = cc.read_cases(run, tmp_path.resolve())
    assert total == 1 and failed == 1
    assert cases[0]["title"] == "a › org.ruff.F401" and "imported but unused" in cases[0]["actual"]


def test_native_cases_limits_and_evidence_paths(tmp_path):
    run = _run(tmp_path)
    (run / "ok.png").write_bytes(b"\x89PNG")
    secret = tmp_path / "secret.png"
    secret.write_bytes(b"no")
    os.symlink(secret, run / "link.png")
    items = [
        {
            "title": "Пустой результат",
            "passed": False,
            "expected": "сообщение",
            "actual": "x" * 5000,
            "evidence": [
                {"kind": "image", "path": "ok.png"},
                {"kind": "image", "path": "../../../../../secret.png"},
                {"kind": "image", "path": str(secret)},
                {"kind": "image", "path": "link.png"},
                {"kind": "image", "path": "ok.sh"},
                {"kind": "text", "text": {"status": 500}},
            ],
        }
    ] + [{"title": f"t{i}", "passed": True} for i in range(240)]
    (run / "cases.json").write_text(json.dumps({"cases": items}), "utf-8")
    cases, total, failed = cc.read_cases(run, tmp_path.resolve())
    assert (total, failed, len(cases)) == (241, 1, cc.MAX_CASES)
    first = cases[0]
    assert len(first["actual"]) == cc.FIELD_CAP and first["actual"].endswith("…")
    assert first["evidence"] == [
        {"kind": "image", "path": str((run / "ok.png").resolve().relative_to(tmp_path.resolve()))},
        {"kind": "text", "text": '{"status": 500}'},
    ]


def test_run_dir_keeps_last_runs_and_sanitizes(tmp_path):
    for _ in range(cc.KEEP_RUNS + 3):
        cc.run_dir(tmp_path, "AH-7", "../../evil")
    base = tmp_path / ".harness" / "reports" / "AH-7"
    dirs = list(base.iterdir())
    assert len(dirs) == 1 and dirs[0].name == "_.._evil"
    assert len([d for d in dirs[0].iterdir() if d.is_dir()]) == cc.KEEP_RUNS


async def test_run_check_cases_log_and_env(tmp_path):
    cases = {
        "cases": [
            {"title": "Код задачи находит её", "passed": True},
            {"title": "Пустой результат", "passed": False, "expected": "сообщение", "actual": ""},
        ]
    }
    write = f"printf '%s' '{json.dumps(cases)}' > \"$HARNESS_CASES\""
    cmd = f'echo "dir=$HARNESS_REPORT_DIR"; {write}; exit 1'
    out = await run_check(
        CheckDef(id="api", title="API", cmd=cmd), tmp_path, 30, kind_ctx=_ctx(tmp_path)
    )
    assert out.passed is False and out.unknowns == []
    art = out.artifacts
    assert art["kind"] == "cases" and (art["total"], art["failed"]) == (2, 1)
    assert art["cases"][0]["title"] == "Пустой результат"
    log = (tmp_path / art["log"]).read_text("utf-8")
    assert "dir=" in log and ".harness/reports/AH-7/api/" in log


async def test_exit_zero_with_failed_case_is_unknown(tmp_path):
    cases = json.dumps({"cases": [{"title": "Сломано", "passed": False}]})
    cmd = f"printf '%s' '{cases}' > \"$HARNESS_CASES\""
    out = await run_check(
        CheckDef(id="x", title="X", cmd=cmd), tmp_path, 30, kind_ctx=_ctx(tmp_path)
    )
    assert out.passed is True and len(out.unknowns) == 1 and "противоречив" in out.unknowns[0]


async def test_without_files_or_context_behaves_as_before(tmp_path):
    plain = CheckDef(id="p", title="P", cmd='echo "[$HARNESS_REPORT_DIR]"; exit 3')
    old = await run_check(plain, tmp_path, 30)
    assert old.artifacts is None and "[]" in old.detail and old.unknowns == []
    new = await run_check(plain, tmp_path, 30, kind_ctx=_ctx(tmp_path))
    assert set(new.artifacts) == {"log"} and new.passed is False


def test_payload_and_context_lines_show_failed_cases():
    art = {
        "kind": "cases",
        "total": 8,
        "failed": 7,
        "cases": [
            {"title": f"случай {i}", "passed": False, "expected": "A", "actual": "B\nтрейс"}
            for i in range(7)
        ],
    }
    lines = failed_case_lines(art)
    assert lines[0] == "✕ случай 0 — ожидали: A; получили: B"
    assert len(lines) == 6 and lines[-1] == "… и ещё упавших случаев: 2"
    assert failed_case_lines({"kind": "visual"}) == []
    out = CheckOutcome(
        check="b", title="Браузер", passed=False, detail="exit 1\n6 passed", artifacts=art
    )
    payload = _checks_payload([out])
    assert "✕ случай 0 — ожидали: A; получили: B" in payload["report"]
    assert "6 passed" not in payload["report"]
    assert payload["checks"][0]["failed_cases"][0].startswith("✕ случай 0")


async def test_reports_do_not_change_fingerprint_or_delta(tmp_path):
    import subprocess

    from daemon.checks import changed_files, worktree_fingerprint

    def git(*a):
        subprocess.run(["git", *a], cwd=tmp_path, check=True, capture_output=True)

    git("init", "-q")
    (tmp_path / "a.txt").write_text("a", "utf-8")
    git("add", ".")
    git("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "init")
    before = await worktree_fingerprint(tmp_path)
    cc.run_dir(tmp_path, "AH-7", "style")
    (cc.run_dir(tmp_path, "AH-7", "style") / "log.txt").write_text("вывод", "utf-8")
    assert await worktree_fingerprint(tmp_path) == before
    assert await changed_files(tmp_path, None) == set()
