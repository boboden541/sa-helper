"""FNR-22 4.3.3 (Т13): дизайн-ревью — узкий контекст (только каталог отчёта),
разрешённые отклонения только из постановки, запрет понижения, необязательный
слой (без подключения не запускается и переходы не держит)."""

from __future__ import annotations

import json
from pathlib import Path

import sqlalchemy as sa
from repository.models import Task

from daemon.acceptance import parse_story_acceptance
from daemon.checks import CheckOutcome
from daemon.runner.agent_runner import RunReport
from daemon.runner.fake_runner import FakeRunner
from daemon.runner.tool_truncator import read_guard_hook
from daemon.scheduler.design_review import (
    OFF_ID,
    allowed_deviations,
    declared_from_spec,
    parse_verdict,
    run_design_reviews,
)
from tests.daemon.test_heartbeat_retry import _maker, _ready_task

SPEC = """# Задача

## Разрешённые отклонения
- шрифт Inter заменён системным (нет лицензии)
- 2. иконки — из набора проекта

## Критерии приёмки
1. Как в эталоне
"""


def test_allowed_deviations_only_from_spec_section():
    items = allowed_deviations(
        ("AH-2", SPEC), ("AH-1", "**Разрешённые отклонения:**\n* тема — только светлая\n")
    )
    assert [i["id"] for i in items] == ["РО-1", "РО-2", "РО-3"]
    assert items[0]["text"].startswith("шрифт Inter") and items[2]["source"] == "AH-1"
    assert all("Как в эталоне" not in i["text"] for i in items)


def test_verdict_allowed_without_spec_ref_is_violation():
    allowed = allowed_deviations(("AH-2", SPEC))
    text = (
        "разбор\n```design-review\n"
        + json.dumps(
            {
                "differences": [
                    {
                        "screen": "card",
                        "place": "шапка",
                        "reference": "одна",
                        "service": "две",
                        "verdict": "allowed",
                        "ref": "мелочь",
                    },
                    {
                        "screen": "card",
                        "place": "шрифт",
                        "reference": "Inter",
                        "service": "Arial",
                        "verdict": "allowed",
                        "ref": "РО-1",
                    },
                    {
                        "screen": "board",
                        "place": "расход",
                        "reference": "31,5 млн",
                        "service": "31500К",
                        "verdict": "minor",
                    },
                ]
            },
            ensure_ascii=False,
        )
        + "\n```"
    )
    diffs = parse_verdict(text, allowed)
    assert [d["verdict"] for d in diffs] == ["violation", "allowed", "violation"]
    assert "не найдено среди разрешённых" in diffs[0]["note"]
    assert diffs[1]["ref"] == "РО-1" and diffs[2]["ref"] is None
    assert parse_verdict("без блока", allowed) is None


async def test_read_guard_limits_reads_to_report_dir(tmp_path):
    """AC-4.3.3.2: сессия ревьюера не читает код и отчёты исполнителя."""
    run_dir = tmp_path / ".harness" / "reports" / "AH-1" / "v" / "r1"
    run_dir.mkdir(parents=True)
    (run_dir / "a.png").write_bytes(b"png")
    (tmp_path / "App.tsx").write_text("код", "utf-8")

    class Req:
        cwd_path = str(run_dir)
        read_root = str(run_dir)

    hook = read_guard_hook(Req(), 100_000)
    deny = await hook({"tool_name": "Read", "tool_input": {"file_path": str(tmp_path / "App.tsx")}})
    assert deny["hookSpecificOutput"]["permissionDecision"] == "deny"
    up = await hook({"tool_name": "Read", "tool_input": {"file_path": "../../../../../App.tsx"}})
    assert up["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert (
        await hook({"tool_name": "Read", "tool_input": {"file_path": str(run_dir / "a.png")}}) == {}
    )
    assert await hook({"tool_name": "Read", "tool_input": {"file_path": "a.png"}}) == {}


def _visual_outcome(root: Path, passed=True, pixel_applied=True) -> CheckOutcome:
    run = root / ".harness" / "reports" / "AH-1" / "visual-main" / "r1"
    (run / "png").mkdir(parents=True)
    for k in ("ref", "svc", "diff"):
        (run / "png" / f"card__light-1440-{k}.png").write_bytes(b"png")
    (run / "report.json").write_text("{}", "utf-8")
    rel = ".harness/reports/AH-1/visual-main/r1"
    images = {k: f"{rel}/png/card__light-1440-{k}.png" for k in ("ref", "svc", "diff")}
    return CheckOutcome(
        check="visual-main",
        title="Сверка карточки",
        passed=passed,
        artifacts={
            "kind": "visual",
            "state": "done",
            "report": f"{rel}/report.json",
            "pixelApplied": pixel_applied,
            "scenarios": [
                {
                    "id": "card",
                    "theme": "light",
                    "width": 1440,
                    "pixelRatio": 0.004,
                    "pixelApplied": pixel_applied,
                    "missing": [],
                    "mismatches": [],
                    "images": images,
                }
            ],
        },
    )


class _Stub:
    def __init__(self, maker, runner=None):
        self._maker = maker
        self.runner = runner
        self.provider_for = []

    async def _provider_for(self, session, agent_id):
        self.provider_for.append(agent_id)
        return {"protocol": "anthropic", "url": "http://x", "model": "vision", "token": "t"}

    async def _registry_skills_md(self, session, names):
        return [f"методология {names[0]}"]


async def test_not_connected_marks_batch_and_holds_nothing(_test_db, tmp_path):
    """Ветвление п.6: модели со зрением нет — пометка в пачке, переход не держит."""
    _agent, code = await _ready_task(_test_db)
    maker = _maker(_test_db)
    async with maker() as s:
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        await s.execute(sa.text("UPDATE agent_profile SET connection_id = NULL"))
        await s.commit()
    out = await run_design_reviews(
        _Stub(maker), task, [_visual_outcome(tmp_path)], str(tmp_path), {}
    )
    assert len(out) == 1 and out[0].check == OFF_ID
    assert out[0].passed and not out[0].unknowns and "не подключено" in out[0].detail
    assert out[0].artifacts["state"] == "not_connected"
    # проваленная визуальная сверка с подменой данных — ревью не запускается вовсе
    failed = _visual_outcome(tmp_path / "f", passed=False)
    assert await run_design_reviews(_Stub(maker), task, [failed], str(tmp_path), {}) == []


async def _connect_reviewer(maker) -> None:
    async with maker() as s:
        cid = (
            await s.execute(
                sa.text(
                    "INSERT INTO connection (id, name, protocol, url, model, token_encrypted, "
                    "token_tail, check_status, is_active, context_window_tokens) VALUES "
                    "(gen_random_uuid(), 'vision-test', 'anthropic', 'http://x', 'vision', "
                    "'\\x00', '0000', 'unchecked', false, 200000) "
                    "ON CONFLICT (name) DO UPDATE SET model = 'vision' RETURNING id"
                )
            )
        ).scalar_one()
        await s.execute(
            sa.text(
                "UPDATE agent_profile SET connection_id = :c WHERE user_id = "
                "(SELECT id FROM \"user\" WHERE name = 'Дизайн-ревьюер')"
            ),
            {"c": cid},
        )
        await s.commit()


async def test_connected_reviewer_sees_only_report_and_returns_violations(_test_db, tmp_path):
    """AC-4.3.3.1/3: нарушения — провал строки; разрешённое постановкой — со ссылкой;
    сессия: рабочий каталог — каталог отчёта, только Read, чтение за его пределы закрыто."""
    _agent, code = await _ready_task(_test_db)
    maker = _maker(_test_db)
    async with maker() as s:
        await s.execute(
            sa.text("UPDATE task SET description_md = :d WHERE code = :c"), {"d": SPEC, "c": code}
        )
        await s.commit()
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
    await _connect_reviewer(maker)
    block = json.dumps(
        {
            "differences": [
                {
                    "screen": "card",
                    "place": "шапка карточки",
                    "reference": "одна шапка",
                    "service": "двойная шапка",
                    "verdict": "violation",
                },
                {
                    "screen": "card",
                    "place": "шрифт",
                    "reference": "Inter",
                    "service": "системный",
                    "verdict": "allowed",
                    "ref": "РО-1",
                },
            ]
        },
        ensure_ascii=False,
    )
    runner = FakeRunner(
        lambda req: RunReport(status="success", raw=f"```design-review\n{block}\n```")
    )
    try:
        out = await run_design_reviews(
            _Stub(maker, runner), task, [_visual_outcome(tmp_path)], str(tmp_path), {}
        )
    finally:
        async with maker() as s:
            await s.execute(sa.text("UPDATE agent_profile SET connection_id = NULL"))
            await s.execute(sa.text("DELETE FROM connection WHERE name = 'vision-test'"))
            await s.commit()
    assert len(out) == 1
    row = out[0]
    assert row.check == "dr-visual-main" and not row.passed and not row.unknowns
    assert "Нарушений: 1, разрешено постановкой: 1" in row.detail
    assert "двойная шапка" in row.detail
    art = row.artifacts
    assert art["state"] == "done" and [d["verdict"] for d in art["differences"]] == [
        "violation",
        "allowed",
    ]
    req = runner.requests[0]
    run_dir = tmp_path / ".harness" / "reports" / "AH-1" / "visual-main" / "r1"
    assert req.cwd_path == str(run_dir) and req.read_root == str(run_dir)
    assert req.allowed_tools == ("Read",) and req.worktree_path is None
    assert req.skills_md == ("методология design-review-methodology",)
    assert "png/card__light-1440-ref.png" in req.context_md and "РО-1" in req.context_md
    assert (run_dir / "design-review-input.md").is_file()
    assert (tmp_path / art["log"]).is_file()


async def test_unparsed_answer_is_unknown(_test_db, tmp_path):
    _agent, code = await _ready_task(_test_db)
    maker = _maker(_test_db)
    async with maker() as s:
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
    await _connect_reviewer(maker)
    runner = FakeRunner(lambda req: RunReport(status="success", raw="Всё красиво"))
    try:
        out = await run_design_reviews(
            _Stub(maker, runner),
            task,
            [_visual_outcome(tmp_path, passed=False, pixel_applied=False)],
            str(tmp_path),
            {},
        )
    finally:
        async with maker() as s:
            await s.execute(sa.text("UPDATE agent_profile SET connection_id = NULL"))
            await s.execute(sa.text("DELETE FROM connection WHERE name = 'vision-test'"))
            await s.commit()
    assert len(out) == 1 and not out[0].passed
    assert "ответ не разобран" in out[0].unknowns[0]


def test_declared_targets_come_from_story_acceptance():
    """Объявление дизайн-ревью живёт в проверках приёмки истории (решение 30.12):
    цели пишутся id декларации, в пачке у сверок префикс acc-."""
    vis = {"id": "vis", "kind": "visual", "reference": "{att:p}/index.html", "scenarios": [{}]}
    spec = parse_story_acceptance(
        "AH-9",
        json.dumps(
            {
                "checks": [
                    vis,
                    {"id": "dr", "kind": "design_review", "title": "Вид", "targets": ["vis"]},
                    {"id": "dr2", "kind": "design_review", "targets": ["acc-other"]},
                ]
            }
        ),
    )
    assert declared_from_spec(spec) == {"acc-vis": "Приёмка: Вид", "acc-other": "Приёмка: dr2"}
    only_vis = parse_story_acceptance("AH-9", json.dumps({"checks": [vis]}))
    assert declared_from_spec(only_vis) is None
    assert declared_from_spec(None) is None
