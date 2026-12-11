"""Уборка ресурсов проб при закрытии прогона (СТ FNR_18 4.2.3): любой исход
закрытия гасит открытые записи реестра; отказ одного ресурса не топит остальные;
живой контур и demo_data — пропуск; ключ qa.cleanup_enabled=false — спит."""

from __future__ import annotations

import uuid

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import async_sessionmaker

import usecase.qa.cleanup as cleanup_mod
from usecase.qa.cleanup import is_live_contour, reap_recently_closed, reap_run_resources
from tests.daemon.test_qa_resource import _mk_task_run


def _maker(engine):
    return async_sessionmaker(engine, expire_on_commit=False)


def test_live_contour_guard():
    assert is_live_contour("ai-harness-daemon")
    assert is_live_contour("ai-harness-daemon-pre-ah282")
    assert is_live_contour("postgres")
    assert is_live_contour("")
    assert not is_live_contour("harness-AH-282")
    assert not is_live_contour("ah284_qa")
    assert not is_live_contour("harness-AH-282-web")


async def _seed_open_resource(_test_db, run_id, kind="container", ref="harness-x-web"):
    async with _maker(_test_db)() as s:
        rid = (
            await s.execute(
                sa.text(
                    "INSERT INTO qa_resource (id, run_id, task_id, kind, ref, note) "
                    "SELECT gen_random_uuid(), :r, task_id, :k, :f, 'n' FROM task_run WHERE id = :r "
                    "RETURNING id"
                ),
                {"r": run_id, "k": kind, "f": ref},
            )
        ).scalar_one()
        await s.commit()
    return rid


async def _close_run(_test_db, run_id):
    async with _maker(_test_db)() as s:
        await s.execute(
            sa.text(
                "UPDATE task_run SET finished_at = now(), outcome='failed' WHERE id = :r"
            ),
            {"r": run_id},
        )
        await s.commit()


async def test_reap_marks_closed_run_resources(_test_db, monkeypatch):
    tid, rid, _ = await _mk_task_run(_test_db)
    rid = uuid.UUID(rid)
    container_id = await _seed_open_resource(_test_db, rid, "container", "harness-AH-999-web")
    stack_id = await _seed_open_resource(_test_db, rid, "stack", "harness-AH-999")
    await _close_run(_test_db, rid)

    async def fake_reap(kind, ref):  # docker не зовём — юнит
        return None

    monkeypatch.setattr(cleanup_mod, "run_reap_command", fake_reap)
    async with _maker(_test_db)() as s:
        result = await reap_run_resources(s, rid)
    assert sorted(result["reaped"]) == ["harness-AH-999", "harness-AH-999-web"]
    assert result["failed"] == []
    async with _maker(_test_db)() as s:
        rows = (
            await s.execute(
                sa.text("SELECT reaped_by, (reaped_at IS NOT NULL) AS done FROM qa_resource")
            )
        ).all()
    assert all(r.reaped_by == "run_close" and r.done for r in rows)


async def test_reap_failure_isolates_resources(_test_db, monkeypatch):
    tid, rid, _ = await _mk_task_run(_test_db)
    rid = uuid.UUID(rid)
    await _seed_open_resource(_test_db, rid, "container", "harness-broken")
    await _seed_open_resource(_test_db, rid, "container", "harness-healthy")
    await _close_run(_test_db, rid)

    async def fake_reap(kind, ref):
        if ref == "harness-broken":
            raise RuntimeError("docker исчез")
        return None

    monkeypatch.setattr(cleanup_mod, "run_reap_command", fake_reap)
    async with _maker(_test_db)() as s:
        result = await reap_run_resources(s, rid)
    assert result["reaped"] == ["harness-healthy"]
    assert result["failed"] == ["harness-broken"]
    # неудачный остался открытым с пометкой причины — доберёт дозор/следующий тик
    async with _maker(_test_db)() as s:
        row = (
            await s.execute(
                sa.text("SELECT reaped_at, note FROM qa_resource WHERE ref='harness-broken'")
            )
        ).first()
    assert row.reaped_at is None and "docker исчез" in row.note


async def test_reap_skips_live_contour_and_demo_data(_test_db, monkeypatch):
    tid, rid, _ = await _mk_task_run(_test_db)
    rid = uuid.UUID(rid)
    await _seed_open_resource(_test_db, rid, "container", "ai-harness-daemon")
    await _seed_open_resource(_test_db, rid, "demo_data", "demo-VITRINA-1")
    await _close_run(_test_db, rid)

    async def must_not_run(kind, ref):  # noqa: ARG001
        raise AssertionError("живой контур и demo_data не убираются автоматом")

    monkeypatch.setattr(cleanup_mod, "run_reap_command", must_not_run)
    async with _maker(_test_db)() as s:
        result = await reap_run_resources(s, rid)
    assert result["reaped"] == []
    assert {s["ref"] for s in result["skipped"]} == {"ai-harness-daemon", "demo-VITRINA-1"}


async def test_tick_reaps_recently_closed_only(_test_db, monkeypatch):
    tid, rid, agent = await _mk_task_run(_test_db)
    rid = uuid.UUID(rid)
    await _close_run(_test_db, rid)
    # второй прогон той же задачи ещё жив — его записи уборка не трогает
    async with _maker(_test_db)() as s:
        rid2 = (
            await s.execute(
                sa.text(
                    "INSERT INTO task_run (id, task_id, agent_id, status_key) "
                    "VALUES (gen_random_uuid(), :t, :a, 'in_progress') RETURNING id"
                ),
                {"t": tid, "a": agent},
            )
        ).scalar_one()
        await s.commit()
    rid2 = uuid.UUID(str(rid2))
    await _seed_open_resource(_test_db, rid, "container", "harness-recent")
    await _seed_open_resource(_test_db, rid2, "container", "harness-alive")

    async def fake_reap(kind, ref):
        return None

    monkeypatch.setattr(cleanup_mod, "run_reap_command", fake_reap)
    async with _maker(_test_db)() as s:
        summary = await reap_recently_closed(s, None, window_seconds=300)
    assert summary["reaped"] == ["harness-recent"]
    async with _maker(_test_db)() as s:
        alive = (
            await s.execute(
                sa.text("SELECT reaped_at FROM qa_resource WHERE ref='harness-alive'")
            )
        ).scalar_one()
    assert alive is None


async def test_disabled_key_puts_cleanup_to_sleep(_test_db, monkeypatch):
    tid, rid, _ = await _mk_task_run(_test_db)
    rid = uuid.UUID(rid)
    await _seed_open_resource(_test_db, rid, "container", "harness-sleeping")
    await _close_run(_test_db, rid)
    async with _maker(_test_db)() as s:
        await s.execute(
            sa.text(
                "INSERT INTO app_setting (key, value) VALUES ('qa.cleanup_enabled','false') "
                "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value"
            )
        )
        await s.commit()

    async def must_not_run(kind, ref):  # noqa: ARG001
        raise AssertionError("ключ выключен — уборка спит")

    monkeypatch.setattr(cleanup_mod, "run_reap_command", must_not_run)
    async with _maker(_test_db)() as s:
        summary = await reap_recently_closed(s, None)
    assert summary.get("disabled") is True
