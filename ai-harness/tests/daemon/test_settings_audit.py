"""Аудит настроек демона (FNR_18 4.1.1-доп): внешняя мутация критического
ключа (инцидент 12.12.2026: max_parallel=0 через exec-SQL мимо API) попадает
в журнал настроек в течение одного тика — было→стало; удаление ключа тоже."""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import async_sessionmaker

from daemon.scheduler.scheduler import Daemon
from daemon.scheduler.ticks import SETTINGS_AUDIT_KEY, SETTINGS_AUDIT_KEYS


def _maker(engine):
    return async_sessionmaker(engine, expire_on_commit=False)


async def _seed_user(_test_db) -> str:
    """Журналу настроек нужен актёр: первый не-чат пользователь (идемпотентно —
    тесты делят одну базу)."""
    async with _maker(_test_db)() as s:
        await s.execute(
            sa.text(
                'INSERT INTO "user" (id, name, user_type, is_chat_bot, password_hash) '
                "VALUES (gen_random_uuid(), 'owner', 'human', false, 'x') "
                "ON CONFLICT (name) DO NOTHING"
            )
        )
        uid = (
            await s.execute(sa.text("SELECT id FROM \"user\" WHERE name = 'owner'"))
        ).scalar_one()
        await s.commit()
    return str(uid)


async def _exec(_test_db, sql: str, **params) -> None:
    async with _maker(_test_db)() as s:
        await s.execute(sa.text(sql), params or None)
        await s.commit()


async def test_first_run_writes_snapshot_without_journal(_test_db):
    await _seed_user(_test_db)
    daemon = Daemon(_maker(_test_db), runner=None)
    async with _maker(_test_db)() as s:
        changed = await daemon._tick_settings_audit(s)
    assert changed == 0
    async with _maker(_test_db)() as s:
        snap = (
            await s.execute(
                sa.text("SELECT value FROM app_setting WHERE key = :k"), {"k": SETTINGS_AUDIT_KEY}
            )
        ).scalar_one()
        n_journal = (
            await s.execute(
                sa.text("SELECT count(*) FROM settings_journal WHERE summary LIKE '%аудит тика%'")
            )
        ).scalar_one()
    import json

    snap_keys = set(json.loads(snap))
    # снапшот = фактические сохранённые ключи (подмножество аудируемых; другие
    # тесты вправе удалять/добавлять ключи — ассерт не должен зависеть от них)
    assert snap_keys <= set(SETTINGS_AUDIT_KEYS)
    assert n_journal == 0


async def test_external_mutation_is_journaled(_test_db):
    await _seed_user(_test_db)
    await _exec(
        _test_db,
        "INSERT INTO app_setting (key, value) VALUES ('daemon.max_parallel', '4') "
        "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
    )
    daemon = Daemon(_maker(_test_db), runner=None)
    async with _maker(_test_db)() as s:
        await daemon._tick_settings_audit(s)
    # внешняя мутация: дефолт 4 → 0, мимо API — журнал фиксирует в один тик
    await _exec(
        _test_db,
        "UPDATE app_setting SET value = '0' WHERE key = 'daemon.max_parallel'",
    )
    async with _maker(_test_db)() as s:
        changed = await daemon._tick_settings_audit(s)
    assert changed == 1
    async with _maker(_test_db)() as s:
        row = (
            await s.execute(
                sa.text(
                    "SELECT entity, summary, diff FROM settings_journal "
                    "ORDER BY created_at DESC LIMIT 1"
                )
            )
        ).first()
    assert row.entity == "settings"
    assert "max_parallel" in row.summary or any(
        d.get("field") == "daemon.max_parallel" for d in row.diff
    )
    diff_entry = next(d for d in row.diff if d.get("field") == "daemon.max_parallel")
    assert diff_entry["old"] == "4" and diff_entry["new"] == "0"


async def test_deleted_key_is_journaled(_test_db):
    await _seed_user(_test_db)
    await _exec(
        _test_db,
        "INSERT INTO app_setting (key, value) VALUES ('daemon.soft_turns', '150') "
        "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
    )
    daemon = Daemon(_maker(_test_db), runner=None)
    async with _maker(_test_db)() as s:
        await daemon._tick_settings_audit(s)
    await _exec(_test_db, "DELETE FROM app_setting WHERE key = 'daemon.soft_turns'")
    async with _maker(_test_db)() as s:
        changed = await daemon._tick_settings_audit(s)
    assert changed == 1
    async with _maker(_test_db)() as s:
        diff = (
            await s.execute(
                sa.text("SELECT diff FROM settings_journal ORDER BY created_at DESC LIMIT 1")
            )
        ).scalar_one()
    assert diff[0]["new"] == "(ключ удалён)"


async def test_audit_keys_exclude_journalled_elsewhere():
    """daemon.paused / runlog.retention_days / agents.tools_dir журналируют
    собственные usecase-ы — детектор их не дублирует."""
    assert "daemon.paused" not in SETTINGS_AUDIT_KEYS
    assert "runlog.retention_days" not in SETTINGS_AUDIT_KEYS
    assert "agents.tools_dir" not in SETTINGS_AUDIT_KEYS
