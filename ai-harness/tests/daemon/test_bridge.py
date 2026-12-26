"""Мост LiteLLM: рендер конфига, env SDK, синхронизация по тику.

Шаг 1 мультипротокола: openai-подключения ведут прогоны через сайдкар —
раньше были заблокированы fast-fail'ом (годны только для чата Eve)."""

from __future__ import annotations

import json

from daemon.bridge import render_config
from daemon.runner.agent_runner import _sdk_env


def test_render_config_lists_openai_routes():
    rows = [
        ("11111111-1111-1111-1111-111111111111", "https://a/v1", "model-a", "tok-a"),
        ("22222222-2222-2222-2222-222222222222", "https://b/v1/", "model-b", "tok-b"),
    ]
    cfg = json.loads(render_config(rows))
    routes = {m["model_name"]: m["litellm_params"] for m in cfg["model_list"]}
    assert set(routes) == {"har-11111111", "har-22222222"}
    assert routes["har-11111111"]["model"] == "openai/model-a"
    assert routes["har-11111111"]["api_base"] == "https://a/v1"
    assert routes["har-11111111"]["api_key"] == "tok-a"
    assert routes["har-22222222"]["api_base"] == "https://b/v1", "хвостовой слэш снят"
    assert cfg["litellm_settings"] == {
        "drop_params": True,
        "use_chat_completions_url_for_anthropic_messages": True,
    }


def test_sdk_env_openai_routes_via_bridge(monkeypatch):
    # СТ FNR-19 4.2.2: SDK мостовых подключений ходит через узел протокола
    # на backend (BRIDGE_PROXY_URL) — хвост стрима пополняет учёт расхода
    monkeypatch.setenv("BRIDGE_PROXY_URL", "http://proxy:8000")
    monkeypatch.setenv("LITELLM_URL", "http://bridge:4000")
    monkeypatch.setenv("LITELLM_MASTER_KEY", "sk-test")
    env = _sdk_env({"protocol": "openai", "bridge_model": "har-abc12345"})
    assert env["ANTHROPIC_BASE_URL"] == "http://proxy:8000"
    assert env["ANTHROPIC_AUTH_TOKEN"] == "sk-test"
    assert env["ANTHROPIC_MODEL"] == "har-abc12345"
    assert "ANTHROPIC_DEFAULT_HAIKU_MODEL" in env


async def test_sync_bridge_renders_and_restarts_on_change(_test_db, tmp_path, monkeypatch):
    import os

    import sqlalchemy as sa
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from daemon.bridge import sync_bridge

    # гейт «только живая БД» (FNR_18) обходится: тест валидирует рендер/рестарт
    monkeypatch.setattr("daemon.bridge.LIVE_DB", os.environ["TEST_DATABASE_URL"].rsplit("/", 1)[-1])

    eng = create_async_engine(os.environ["TEST_DATABASE_URL"])
    try:
        async with async_sessionmaker(eng)() as s:
            await s.execute(
                sa.text(
                    "INSERT INTO connection (id, name, protocol, url, model, "
                    "token_encrypted, token_tail, check_status, is_active) "
                    "VALUES (gen_random_uuid(), 'X', 'openai', 'https://prov/v1', "
                    "'m-1', 'enc', 'xx', 'unchecked', false)"
                )
            )
            await s.commit()
            monkeypatch.setattr("daemon.bridge.CONFIG_PATH", str(tmp_path / "config.yaml"))

            async def fake_decrypt(session, conn):
                return "tok-xyz"

            monkeypatch.setattr("usecase.settings.connections.get_decrypted_token", fake_decrypt)

            def fake_run(*a, **kw):
                return None

            monkeypatch.setattr("daemon.bridge.subprocess.run", fake_run)
            r1 = await sync_bridge(s)
            assert r1 == "rendered"
            assert "har-" in (tmp_path / "config.yaml").read_text()
            r2 = await sync_bridge(s)
            assert r2 is None
            await s.execute(sa.text("UPDATE connection SET model='m-2' WHERE name='X'"))
            await s.commit()
            r3 = await sync_bridge(s)
            assert r3 == "rendered"
    finally:
        await eng.dispose()


def test_bridge_model_name_and_5tuple_routes():
    from daemon.bridge import bridge_model_name

    cid = "11111111-1111-1111-1111-111111111111"
    assert bridge_model_name(cid, "gpt-5", is_default=True) == "har-11111111"
    fast = bridge_model_name(cid, "gpt-5-mini", is_default=False)
    assert fast.startswith("har-11111111-")
    assert fast != "har-11111111"

    cfg = json.loads(
        render_config(
            [
                (cid, "https://a/v1", "gpt-5", "tok-a", "har-11111111"),
                (cid, "https://a/v1", "gpt-5-mini", "tok-a", fast),
            ]
        )
    )
    routes = {m["model_name"]: m["litellm_params"]["model"] for m in cfg["model_list"]}
    assert routes == {"har-11111111": "openai/gpt-5", fast: "openai/gpt-5-mini"}


def test_sdk_env_fast_model_anthropic_proxy_and_timeout(monkeypatch):
    monkeypatch.setenv("BRIDGE_PROXY_URL", "http://proxy:8000")
    monkeypatch.setenv("LITELLM_MASTER_KEY", "sk-test")
    monkeypatch.setenv("BRIDGE_PROXY_ANTHROPIC", "1")

    # OpenAI с отдельной fast_model + run_id + bash timeout
    oai = _sdk_env(
        {
            "protocol": "openai",
            "bridge_model": "har-11111111",
            "bridge_fast_model": "har-11111111-fast",
        },
        command_timeout_seconds=300,
        run_id="run-123",
    )
    assert oai["ANTHROPIC_MODEL"] == "har-11111111"
    assert oai["ANTHROPIC_DEFAULT_HAIKU_MODEL"] == "har-11111111-fast"
    assert oai["BASH_DEFAULT_TIMEOUT_MS"] == "300000"
    assert oai["BASH_MAX_TIMEOUT_MS"] == "300000"
    assert oai["ANTHROPIC_CUSTOM_HEADERS"] == "x-harness-run-id: run-123"
    # фоновые команды выключены у любого подключения (обрыв канала хуков)
    assert oai["CLAUDE_CODE_DISABLE_BACKGROUND_TASKS"] == "1"
    assert _sdk_env(None)["CLAUDE_CODE_DISABLE_BACKGROUND_TASKS"] == "1"

    # Anthropic через backend-прокси учёта + отдельная fast_model
    ant = _sdk_env(
        {
            "protocol": "anthropic",
            "connection_id": "22222222-2222-2222-2222-222222222222",
            "proxy_anthropic": True,
            "url": "https://api.z.ai/api/anthropic",
            "token": "secret-z",
            "model": "glm-5",
            "fast_model": "glm-4.5-air",
        },
        run_id="run-456",
    )
    assert ant["ANTHROPIC_BASE_URL"] == (
        "http://proxy:8000/v1/anthropic/22222222-2222-2222-2222-222222222222"
    )
    assert ant["ANTHROPIC_AUTH_TOKEN"] == "sk-test"
    assert ant["ANTHROPIC_MODEL"] == "glm-5"
    assert ant["ANTHROPIC_DEFAULT_HAIKU_MODEL"] == "glm-4.5-air"
    assert ant["ANTHROPIC_CUSTOM_HEADERS"] == "x-harness-run-id: run-456"

    # Аварийный флаг BRIDGE_PROXY_ANTHROPIC=0 — возврат на прямой URL
    monkeypatch.setenv("BRIDGE_PROXY_ANTHROPIC", "0")
    direct = _sdk_env(
        {
            "protocol": "anthropic",
            "connection_id": "22222222-2222-2222-2222-222222222222",
            "proxy_anthropic": True,
            "url": "https://api.z.ai/api/anthropic",
            "token": "secret-z",
            "model": "glm-5",
            "fast_model": "glm-4.5-air",
        }
    )
    assert direct["ANTHROPIC_BASE_URL"] == "https://api.z.ai/api/anthropic"
    assert direct["ANTHROPIC_AUTH_TOKEN"] == "secret-z"


async def test_sync_bridge_includes_fast_model_and_agent_overrides(_test_db, tmp_path, monkeypatch):
    import os

    import sqlalchemy as sa
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from daemon.bridge import bridge_model_name, sync_bridge

    monkeypatch.setattr("daemon.bridge.LIVE_DB", os.environ["TEST_DATABASE_URL"].rsplit("/", 1)[-1])
    eng = create_async_engine(os.environ["TEST_DATABASE_URL"])
    cid = None
    uid = None
    try:
        async with async_sessionmaker(eng)() as s:
            cid = (
                await s.execute(
                    sa.text(
                        "INSERT INTO connection (id, name, protocol, url, model, fast_model, "
                        "token_encrypted, token_tail, check_status, is_active) "
                        "VALUES (gen_random_uuid(), 'OAI-Route', 'openai', 'https://prov/v1', "
                        "'m-main', 'm-fast', 'enc', 'xx', 'unchecked', false) RETURNING id"
                    )
                )
            ).scalar_one()
            uid = (
                await s.execute(
                    sa.text(
                        'INSERT INTO "user" (id, name, user_type) '
                        "VALUES (gen_random_uuid(), 'Агент-Оверрайд', 'agent') RETURNING id"
                    )
                )
            ).scalar_one()
            await s.execute(
                sa.text(
                    "INSERT INTO agent_profile (user_id, role, connection_id, model) "
                    "VALUES (:u, 'роль', :c, 'm-agent-custom')"
                ),
                {"u": str(uid), "c": str(cid)},
            )
            await s.commit()

            cfg_path = tmp_path / "config.yaml"
            monkeypatch.setattr("daemon.bridge.CONFIG_PATH", str(cfg_path))

            async def fake_decrypt(session, conn):
                return "tok-xyz"

            monkeypatch.setattr("usecase.settings.connections.get_decrypted_token", fake_decrypt)
            monkeypatch.setattr("daemon.bridge.subprocess.run", lambda *a, **kw: None)

            assert await sync_bridge(s) == "rendered"
            cfg = json.loads(cfg_path.read_text())
            routes = {m["model_name"]: m["litellm_params"]["model"] for m in cfg["model_list"]}
            assert routes[bridge_model_name(str(cid), "m-main", is_default=True)] == "openai/m-main"
            assert (
                routes[bridge_model_name(str(cid), "m-fast", is_default=False)] == "openai/m-fast"
            )
            assert (
                routes[bridge_model_name(str(cid), "m-agent-custom", is_default=False)]
                == "openai/m-agent-custom"
            )
    finally:
        async with async_sessionmaker(eng)() as s:
            if uid is not None:
                await s.execute(
                    sa.text("DELETE FROM agent_profile WHERE user_id = :u"), {"u": str(uid)}
                )
                await s.execute(sa.text('DELETE FROM "user" WHERE id = :u'), {"u": str(uid)})
            if cid is not None:
                await s.execute(sa.text("DELETE FROM connection WHERE id = :c"), {"c": str(cid)})
            await s.commit()
        await eng.dispose()
