"""Ночной дозор (СТ FNR_18 4.2.4): осиротевшие записи реестра убираются и
помечаются «nightly»; живой контур/demo_data/защищённые имена пропускаются;
раз в сутки (второй вызов в тот же день — пропуск); ключ выключен — спит."""

from __future__ import annotations

import uuid

import sqlalchemy as sa
import usecase.qa.cleanup as cleanup_mod
from sqlalchemy.ext.asyncio import async_sessionmaker
from usecase.qa.cleanup import nightly_orphan_sweep

from tests.daemon.test_qa_resource import _mk_task_run


def _maker(engine):
    return async_sessionmaker(engine, expire_on_commit=False)


async def _seed(_test_db, run_id, kind, ref, hours_old=48):
    async with _maker(_test_db)() as s:
        rid = (
            await s.execute(
                sa.text(
                    "INSERT INTO qa_resource (id, run_id, task_id, kind, ref, note, registered_at) "
                    "SELECT gen_random_uuid(), :r, task_id, :k, :f, 'n', "
                    "now() - make_interval(hours => :h) "
                    "FROM task_run WHERE id = :r RETURNING id"
                ),
                {"r": run_id, "k": kind, "f": ref, "h": hours_old},
            )
        ).scalar_one()
        await s.commit()
    return rid


async def _set_setting(_test_db, key, value):
    async with _maker(_test_db)() as s:
        await s.execute(
            sa.text(
                "INSERT INTO app_setting (key, value) VALUES (:k, :v) "
                "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value"
            ),
            {"k": key, "v": value},
        )
        await s.commit()


async def _reset_sweep(_test_db):
    """Тесты делят базу: дневной гейт и ключ дозора сбрасываются на каждый тест."""
    async with _maker(_test_db)() as s:
        await s.execute(sa.text("DELETE FROM app_setting WHERE key = 'qa.orphan_sweep_last'"))
        await s.execute(sa.text("DELETE FROM app_setting WHERE key = 'qa.orphan_sweep_enabled'"))
        await s.commit()


async def test_orphans_reaped_and_marked_nightly(_test_db, monkeypatch):
    await _reset_sweep(_test_db)
    tid, rid, _ = await _mk_task_run(_test_db)
    rid = uuid.UUID(rid)
    await _seed(_test_db, rid, "database", "ah_old_qa")
    # закрытый прогон — запись осиротевшая
    async with _maker(_test_db)() as s:
        await s.execute(
            sa.text("UPDATE task_run SET finished_at = now(), outcome='success' WHERE id = :r"),
            {"r": rid},
        )
        await s.commit()

    async def fake_reap(kind, ref):
        return None

    monkeypatch.setattr(cleanup_mod, "run_reap_command", fake_reap)
    async with _maker(_test_db)() as s:
        result = await nightly_orphan_sweep(s)
    assert result["registry"] == ["ah_old_qa"]
    async with _maker(_test_db)() as s:
        row = (
            await s.execute(sa.text("SELECT reaped_by FROM qa_resource WHERE ref='ah_old_qa'"))
        ).scalar_one()
    assert row == "nightly"
    # второй вызов в те же сутки — пропуск (раз в сутки)
    async with _maker(_test_db)() as s:
        again = await nightly_orphan_sweep(s)
    assert again.get("skipped_today") is True


async def test_active_run_resource_not_orphan(_test_db, monkeypatch):
    await _reset_sweep(_test_db)
    tid, rid, _ = await _mk_task_run(_test_db)
    rid = uuid.UUID(rid)
    await _seed(_test_db, rid, "container", "harness-still-working", hours_old=72)

    async def must_not_run(kind, ref):  # noqa: ARG001
        raise AssertionError("прогон жив — запись не осиротевшая")

    monkeypatch.setattr(cleanup_mod, "run_reap_command", must_not_run)
    async with _maker(_test_db)() as s:
        result = await nightly_orphan_sweep(s)
    assert result["registry"] == []


async def test_protected_container_names_skipped(_test_db, monkeypatch):
    await _reset_sweep(_test_db)
    tid, rid, _ = await _mk_task_run(_test_db)
    rid = uuid.UUID(rid)
    await _seed(_test_db, rid, "container", "ai-harness-daemon", hours_old=72)
    async with _maker(_test_db)() as s:
        await s.execute(
            sa.text("UPDATE task_run SET finished_at = now() WHERE id = :r"), {"r": rid}
        )
        await s.commit()

    seen: list[str] = []

    async def fake_reap(kind, ref):
        seen.append(ref)

    monkeypatch.setattr(cleanup_mod, "run_reap_command", fake_reap)
    monkeypatch.setattr(
        cleanup_mod.asyncio,
        "create_subprocess_exec",
        _fake_docker_ps(["uatdb-mssql", "fnr8-worker"]),
    )
    async with _maker(_test_db)() as s:
        result = await nightly_orphan_sweep(s)
    assert seen == []  # живой контур из реестра не убирался
    assert set(result["containers"]) == set()  # защищённые имена пропущены
    assert {n for n in result["skipped"]} >= {"uatdb-mssql", "fnr8-worker"}


class _FakeProc:
    def __init__(self, out: bytes):
        self._out = out

    async def communicate(self):
        return self._out, b""

    def kill(self):
        pass


def _fake_docker_ps(names: list[str]):
    async def factory(*args, **kwargs):  # noqa: ARG001
        return _FakeProc(("\n".join(names)).encode())

    return factory


async def test_disabled_key_sleeps(_test_db):
    await _reset_sweep(_test_db)
    tid, rid, _ = await _mk_task_run(_test_db)
    rid = uuid.UUID(rid)
    await _seed(_test_db, rid, "database", "ah_qa_sleep")
    async with _maker(_test_db)() as s:
        await s.execute(
            sa.text("UPDATE task_run SET finished_at = now() WHERE id = :r"), {"r": rid}
        )
        await s.commit()
    await _set_setting(_test_db, "qa.orphan_sweep_enabled", "false")
    async with _maker(_test_db)() as s:
        result = await nightly_orphan_sweep(s)
    assert result.get("disabled") is True
