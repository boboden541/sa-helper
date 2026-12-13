"""Мост только у живого демона (FNR_18): sync_bridge на веточном/песочном
демоне (БД != живая) не рендерит конфиг и не рестартует живой сайдкар."""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import async_sessionmaker

import daemon.bridge as bridge_mod
from daemon.bridge import sync_bridge


def _maker(engine):
    return async_sessionmaker(engine, expire_on_commit=False)


async def test_branch_daemon_never_touches_bridge(_test_db, monkeypatch):
    """База песка/ветки (имя != живая): sync_bridge — no-op, рестарта
    живого сайдкара нет, даже если в песочной БД есть openai-подключения."""
    monkeypatch.setattr(bridge_mod, "LIVE_DB", "definitely_not_this_db")
    called = []

    async def fake_run(*a, **k):  # noqa: ARG001
        called.append(a)
        return None

    monkeypatch.setattr(bridge_mod.asyncio, "create_subprocess_exec", fake_run)
    async with _maker(_test_db)() as s:
        # в песочной БД есть openai-подключение — но синхронизации не будет
        await s.execute(
            sa.text(
                "INSERT INTO connection (id, name, protocol, url, model, token_encrypted, "
                "token_tail, is_active) VALUES (gen_random_uuid(), 'sb-conn', 'openai', "
                "'http://x', 'm', '\\x00'::bytea, 'aa', false) ON CONFLICT (name) DO NOTHING"
            )
        )
        await s.commit()
        result = await sync_bridge(s)
    assert result is None, "веточный/песочный демон не синхронизирует мост"
    assert called == []


async def test_live_daemon_syncs_bridge(_test_db, monkeypatch, tmp_path):
    """Живая база: sync_bridge работает штатно (рендерит конфиг).
    Рестарт сайдкара подменён: суть теста — рендер и вызов рестарта, а не
    живой docker (его нет в CI — инцидент первого CI-пула концепта Б)."""
    monkeypatch.setattr(bridge_mod, "LIVE_DB", _test_db.url.database)
    monkeypatch.setattr(bridge_mod, "CONFIG_PATH", str(tmp_path / "config.yaml"))
    restarted = []
    monkeypatch.setattr(
        bridge_mod.subprocess, "run", lambda *a, **k: restarted.append(a) or None
    )
    async with _maker(_test_db)() as s:
        result = await sync_bridge(s)
    assert result == "rendered"
    assert len(restarted) == 1, "рестарт сайдкара вызван после рендера"
