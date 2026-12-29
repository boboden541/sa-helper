"""Скорость пакета приёмки истории (AH-384, 29.12.2026): вливание AH-496 ждало
пакет 42 минуты — 10 проверок строго по очереди, каждая красная по два раза,
хотя 8 из 10 были красными и до вливания («экран ещё не сделан»).

Перед вливанием гоняется только зелёное на ветке истории (остановить вливание
может лишь его поломка), повтор красной — только где красное что-то решает,
визуальные сверки идут параллельно."""

from __future__ import annotations

import asyncio
import datetime as dt
import uuid

import pytest
import sqlalchemy as sa
from repository.models import Task
from usecase.story.story_pack import PackBatch, PackRow

from daemon.checks import CheckDef
from daemon.scheduler.pack_run import guarded_checks, run_pack_checks, scope_row
from tests.daemon.test_fnr22_story_pack import _baseline, _restore, _setup


def _def(check_id: str, kind: str = "cmd") -> CheckDef:
    return CheckDef(id=check_id, title=f"Проверка {check_id}", cmd="true", kind=kind)


def _batch(**green: bool) -> PackBatch:
    rows = [PackRow(c, c, ok, [], "", {}) for c, ok in green.items()]
    return PackBatch(uuid.uuid4(), "ветка истории", dt.datetime.now(dt.timezone.utc), rows)


# --- что охраняется перед вливанием --------------------------------------------


def test_guarded_checks_keep_only_green_on_story_branch():
    defs = [_def("a"), _def("b"), _def("c")]
    keep, idle = guarded_checks(defs, _batch(a=True, b=False))
    assert [d.id for d in keep] == ["a"]
    assert [d.id for d in idle] == ["b", "c"], "красное и новое — не охраняются"


def test_guarded_checks_without_story_branch_batch_take_all():
    defs = [_def("a"), _def("b")]
    keep, idle = guarded_checks(defs, None)
    assert keep == defs and idle == []


def test_scope_row_explains_skipped_checks():
    row = scope_row([_def("a")], [_def("b"), _def("c")])
    assert row.passed and not row.unknowns, "строка-пояснение вливание не держит"
    assert "Охраняются зелёные на ветке истории: 1" in row.detail
    assert "Проверка b, Проверка c" in row.detail


# --- как гоняются проверки ------------------------------------------------------


class _Probe:
    def __init__(self) -> None:
        self.running: set[str] = set()
        self.peak_visual = 0
        self.order: list[str] = []
        self.overlap_first = False

    async def __call__(self, d: CheckDef):
        if self.running and d.id == "v1":
            self.overlap_first = True
        if "v1" in self.running:
            self.overlap_first = True
        self.running.add(d.id)
        self.order.append(d.id)
        visual_now = sum(1 for r in self.running if r.startswith("v"))
        self.peak_visual = max(self.peak_visual, visual_now)
        await asyncio.sleep(0.05)
        self.running.discard(d.id)
        return d.id


async def test_visual_checks_run_in_parallel_after_warmup():
    defs = [_def("v1", "visual"), _def("c1"), _def("v2", "visual"), _def("v3", "visual")]
    defs += [_def("c2"), _def("v4", "visual")]
    probe = _Probe()
    results = await run_pack_checks(defs, probe, parallel=2)
    assert results == [d.id for d in defs], "порядок результатов — как в декларации"
    assert probe.order[0] == "v1" and not probe.overlap_first, "первая идёт одна (прогрев)"
    assert probe.peak_visual == 2, "не больше двух сверок одновременно"
    assert probe.order.index("c1") < probe.order.index("c2"), "команды — по очереди"


async def test_parallel_one_keeps_strict_order():
    defs = [_def("v1", "visual"), _def("v2", "visual"), _def("c1")]
    probe = _Probe()
    await run_pack_checks(defs, probe, parallel=1)
    assert probe.order == ["v1", "v2", "c1"] and probe.peak_visual == 1


async def test_failed_check_cancels_the_rest():
    cancelled: list[str] = []

    async def run_one(d: CheckDef):
        if d.id == "v2":
            raise RuntimeError("сверка упала")
        try:
            await asyncio.sleep(5)
        except asyncio.CancelledError:
            cancelled.append(d.id)
            raise
        return d.id

    async def warm(d: CheckDef):
        return d.id if d.id == "v1" else await run_one(d)

    defs = [_def("v1", "visual"), _def("v2", "visual"), _def("v3", "visual"), _def("c1")]
    with pytest.raises(ExceptionGroup):
        await run_pack_checks(defs, warm, parallel=3)
    assert set(cancelled) == {"v3", "c1"}, "остальные проверки не живут сиротами"


# --- повтор красной проверки в пакете ветки истории ------------------------------


async def test_branch_pack_retries_red_only_where_it_decides(_test_db, tmp_path, monkeypatch):
    from daemon.scheduler import story_pack as sp

    daemon, maker, root, code, story_code, story_branch, _agent, old = await _setup(
        _test_db, tmp_path
    )
    calls: list[str] = []
    real_check = sp.StoryPackMixin._pack_check

    async def counting(self, defn, cwd, timeout, vctx):
        calls.append(defn.id)
        return await real_check(self, defn, cwd, timeout, vctx)

    monkeypatch.setattr(sp.StoryPackMixin, "_pack_check", counting)
    try:
        await _baseline(daemon, maker, root, story_code, story_branch)
        assert calls.count("later") == 2, "первая пачка ветки — повтор у всех"

        calls.clear()
        await _baseline(daemon, maker, root, story_code, story_branch)
        assert calls.count("later") == 1, "красное и до того, дети в работе — без повтора"
        assert calls.count("feat") == 1 and calls.count("base") == 1

        async with maker() as s:
            await s.execute(sa.update(Task).where(Task.code == code).values(status_key="done"))
            await s.commit()
        calls.clear()
        await _baseline(daemon, maker, root, story_code, story_branch)
        assert calls.count("later") == 2, "детей не осталось — финальный пакет с повтором"
    finally:
        await _restore(maker, code, old)


async def test_pack_parallel_setting(_test_db, tmp_path):
    daemon, maker, _root, code, _story, _branch, _agent, old = await _setup(_test_db, tmp_path)
    try:
        async with maker() as s:
            assert await daemon._pack_parallel(s) == 2
            await s.execute(
                sa.text(
                    "INSERT INTO app_setting (key, value) VALUES ('story_pack.parallel', '0') "
                    "ON CONFLICT (key) DO UPDATE SET value = '0'"
                )
            )
            await s.commit()
            assert await daemon._pack_parallel(s) == 1, "ноль и меньше — по очереди"
            await s.execute(sa.text("DELETE FROM app_setting WHERE key = 'story_pack.parallel'"))
            await s.commit()
    finally:
        await _restore(maker, code, old)
