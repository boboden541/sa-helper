"""Клон-шаг ночного дозора (СТ FNR-20 4.2.1): тома по конвенции клон-нод
без записи реестра старше порога — уведомление владельцу; молодые,
зарегистрированные и защищённые — молчат; автоудалений нет; ключ выключен —
проверка спит; чистый обход снимает открытое уведомление."""

from __future__ import annotations

import uuid

import sqlalchemy as sa
import usecase.qa.cleanup as cleanup_mod
from sqlalchemy.ext.asyncio import async_sessionmaker
from usecase.qa.cleanup import check_unregistered_clones

from tests.daemon.test_qa_resource import _mk_task_run


def _maker(engine):
    return async_sessionmaker(engine, expire_on_commit=False)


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


async def _reset_clone_settings(_test_db):
    """Тесты делят базу: клон-ключ, защищённые имена и уведомления дозора
    изолируются на каждый тест."""
    async with _maker(_test_db)() as s:
        await s.execute(sa.text("DELETE FROM app_setting WHERE key LIKE 'qa.clone_orphan%'"))
        await s.execute(sa.text("DELETE FROM app_setting WHERE key = 'qa.orphan_protected_names'"))
        await s.execute(
            sa.text(
                "DELETE FROM notification WHERE code = 'DAEMON' "
                "AND event_key = 'orphan_clone_resources'"
            )
        )
        await s.commit()


def _volumes(names, ages):
    """Стабы дозора: метки создания фиксируются ОДИН РАЗ (в момент setup) —
    возраст не плывёт между «созданием» стаба и чтением now в проверке."""
    import datetime as dt

    base = dt.datetime.now(dt.timezone.utc)
    fixed = {n: base - dt.timedelta(days=ages[n]) for n in names}

    async def fake_list():
        return list(names)

    async def fake_created(name):  # noqa: ARG001
        return fixed[name]

    return fake_list, fake_created


async def test_old_unregistered_volume_notifies(_test_db, monkeypatch):
    await _reset_clone_settings(_test_db)
    vol = "harness-ah278-clone_pgdata"
    fake_list, fake_created = _volumes([vol], {vol: 10})
    monkeypatch.setattr(cleanup_mod, "list_clone_volumes", fake_list)
    monkeypatch.setattr(cleanup_mod, "volume_created_at", fake_created)
    async with _maker(_test_db)() as s:
        result = await check_unregistered_clones(s)
    assert len(result["clone_orphans"]) == 1
    assert result["clone_orphans"][0]["ref"] == "harness-ah278-clone_pgdata"
    assert result["clone_orphans"][0]["age_days"] == 10
    async with _maker(_test_db)() as s:
        row = (
            await s.execute(
                sa.text(
                    "SELECT message, tech_detail FROM notification "
                    "WHERE code = 'DAEMON' AND event_key = 'orphan_clone_resources' "
                    "AND resolved_at IS NULL"
                )
            )
        ).first()
    assert row is not None
    assert "harness-ah278-clone_pgdata" in row.message
    assert "10 сут" in row.message


async def test_young_volume_silent(_test_db, monkeypatch):
    await _reset_clone_settings(_test_db)
    vol = "harness-ah300-clone_pgdata"
    fake_list, fake_created = _volumes([vol], {vol: 2})
    monkeypatch.setattr(cleanup_mod, "list_clone_volumes", fake_list)
    monkeypatch.setattr(cleanup_mod, "volume_created_at", fake_created)
    async with _maker(_test_db)() as s:
        result = await check_unregistered_clones(s)
    assert result["clone_orphans"] == []
    assert vol in result["clone_skipped"]
    async with _maker(_test_db)() as s:
        open_row = (
            await s.execute(
                sa.text(
                    "SELECT 1 FROM notification WHERE code = 'DAEMON' "
                    "AND event_key = 'orphan_clone_resources' AND resolved_at IS NULL"
                )
            )
        ).scalar_one_or_none()
    assert open_row is None


async def test_boundary_age_equal_grace_silent(_test_db, monkeypatch):
    await _reset_clone_settings(_test_db)
    vol = "harness-ah305-clone_pgdata"
    fake_list, fake_created = _volumes([vol], {vol: 7})
    monkeypatch.setattr(cleanup_mod, "list_clone_volumes", fake_list)
    monkeypatch.setattr(cleanup_mod, "volume_created_at", fake_created)
    async with _maker(_test_db)() as s:
        result = await check_unregistered_clones(s)
    assert result["clone_orphans"] == []


async def test_registered_volume_silent(_test_db, monkeypatch):
    await _reset_clone_settings(_test_db)
    tid, rid, _ = await _mk_task_run(_test_db)
    async with _maker(_test_db)() as s:
        await s.execute(
            sa.text(
                "INSERT INTO qa_resource (id, run_id, task_id, kind, ref, note) "
                "VALUES (gen_random_uuid(), :r, :t, 'stack', 'harness-ah302-clone', 'n')"
            ),
            {"r": uuid.UUID(rid), "t": tid},
        )
        await s.commit()
    vol = "harness-ah302-clone_pgdata"
    fake_list, fake_created = _volumes([vol], {vol: 30})
    monkeypatch.setattr(cleanup_mod, "list_clone_volumes", fake_list)
    monkeypatch.setattr(cleanup_mod, "volume_created_at", fake_created)
    async with _maker(_test_db)() as s:
        result = await check_unregistered_clones(s)
    assert result["clone_orphans"] == []
    assert vol in result["clone_skipped"]


async def test_clean_sweep_resolves_notification(_test_db, monkeypatch):
    await _reset_clone_settings(_test_db)
    async with _maker(_test_db)() as s:
        await s.execute(
            sa.text(
                "INSERT INTO notification (id, code, event_key, message) "
                "VALUES (gen_random_uuid(), 'DAEMON', 'orphan_clone_resources', 'старый вопрос')"
            )
        )
        await s.commit()

    async def empty_list():
        return []

    monkeypatch.setattr(cleanup_mod, "list_clone_volumes", empty_list)
    async with _maker(_test_db)() as s:
        result = await check_unregistered_clones(s)
    assert result["clone_orphans"] == []
    async with _maker(_test_db)() as s:
        open_row = (
            await s.execute(
                sa.text(
                    "SELECT 1 FROM notification WHERE code = 'DAEMON' "
                    "AND event_key = 'orphan_clone_resources' AND resolved_at IS NULL"
                )
            )
        ).scalar_one_or_none()
    assert open_row is None


async def test_disabled_key_sleeps_without_docker(_test_db, monkeypatch):
    await _reset_clone_settings(_test_db)
    await _set_setting(_test_db, "qa.clone_orphan_grace_days", "false")

    def must_not_list():
        raise AssertionError("ключ выключен — docker не вызывается")

    monkeypatch.setattr(cleanup_mod, "list_clone_volumes", must_not_list)
    async with _maker(_test_db)() as s:
        result = await check_unregistered_clones(s)
    assert result.get("disabled") is True
    assert result["clone_orphans"] == []


async def test_protected_name_skipped(_test_db, monkeypatch):
    await _reset_clone_settings(_test_db)
    await _set_setting(_test_db, "qa.orphan_protected_names", "fnr8")
    vol = "harness-fnr8-clone_pgdata"
    fake_list, fake_created = _volumes([vol], {vol: 30})
    monkeypatch.setattr(cleanup_mod, "list_clone_volumes", fake_list)
    monkeypatch.setattr(cleanup_mod, "volume_created_at", fake_created)
    async with _maker(_test_db)() as s:
        result = await check_unregistered_clones(s)
    assert result["clone_orphans"] == []
    assert vol in result["clone_skipped"]


async def test_volume_without_age_skipped(_test_db, monkeypatch):
    await _reset_clone_settings(_test_db)
    vol = "harness-ah999-clone_pgdata"

    async def fake_created(name):  # noqa: ARG001
        return None

    async def fake_list():
        return [vol]

    monkeypatch.setattr(cleanup_mod, "list_clone_volumes", fake_list)
    monkeypatch.setattr(cleanup_mod, "volume_created_at", fake_created)
    async with _maker(_test_db)() as s:
        result = await check_unregistered_clones(s)
    assert result["clone_orphans"] == []
    assert vol in result["clone_skipped"]


async def test_nightly_sweep_includes_clone_step(_test_db, monkeypatch):
    from usecase.qa.cleanup import nightly_orphan_sweep

    async with _maker(_test_db)() as s:
        await s.execute(sa.text("DELETE FROM app_setting WHERE key = 'qa.orphan_sweep_last'"))
        await s.commit()
    vol = "harness-ah310-clone_pgdata"
    fake_list, fake_created = _volumes([vol], {vol: 12})
    monkeypatch.setattr(cleanup_mod, "list_clone_volumes", fake_list)
    monkeypatch.setattr(cleanup_mod, "volume_created_at", fake_created)

    async def fake_reap(kind, ref):  # noqa: ARG001
        return None

    monkeypatch.setattr(cleanup_mod, "run_reap_command", fake_reap)
    async with _maker(_test_db)() as s:
        result = await nightly_orphan_sweep(s)
    assert len(result.get("clone_orphans", [])) == 1
    assert result["clone_orphans"][0]["ref"] == vol
    async with _maker(_test_db)() as s:
        await s.execute(sa.text("DELETE FROM app_setting WHERE key = 'qa.orphan_sweep_last'"))
        await s.commit()
