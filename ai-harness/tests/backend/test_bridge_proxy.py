"""Узел протокола моста (СТ FNR-19 4.2.2): извлечение session из metadata,
SSE-тап usage финального message_delta, срез prompt_cache_key, накопление
дельты на task_run по session_id (незакрытые только)."""

from __future__ import annotations

import json

import sqlalchemy as sa
from api.controllers.bridge import (
    _accumulate,
    _event_usage,
    _session_from_body,
    _SSETail,
    _strip_prompt_cache_key,
)
from repository.models import TaskRun
from sqlalchemy.ext.asyncio import async_sessionmaker

_USER_ID_JSON = json.dumps(
    {
        "device_id": "x",
        "account_uuid": "",
        "session_id": "11111111-2222-3333-4444-555555555555",
        "cc_entrypoint": "sdk-py",
    }
)


def _body(**overrides) -> bytes:
    data = {
        "model": "har-x",
        "messages": [{"role": "user", "content": "привет"}],
        "metadata": {"user_id": _USER_ID_JSON},
    }
    data.update(overrides)
    return json.dumps(data).encode()


async def test_session_from_live_metadata_shape():
    assert _session_from_body(_body()) == "11111111-2222-3333-4444-555555555555"


async def test_session_legacy_and_plain_and_missing():
    legacy = json.dumps({"metadata": {"user_id": "user_abc_session_deadbeef"}}).encode()
    assert _session_from_body(legacy) == "deadbeef"
    plain = json.dumps({"metadata": {"user_id": "person", "session_id": "s-1"}}).encode()
    assert _session_from_body(plain) == "s-1"
    assert _session_from_body(b'{"model": "m"}') is None
    assert _session_from_body(b"not json") is None


def test_event_usage_and_tail_chunk_boundaries():
    event = (
        b"event: message_delta\n"
        b'data: {"type":"message_delta","delta":{"stop_reason":"end_turn"},'
        b'"usage":{"input_tokens":19,"output_tokens":69}}\n\n'
    )
    found = _event_usage(event)
    assert found == {
        "input_tokens": 19,
        "output_tokens": 69,
        "cache_read_input_tokens": 0,
        "cache_creation_input_tokens": 0,
    }
    assert _event_usage(b'data: {"type":"message_stop"}\n\n') is None

    # событие разрезано границей чанка пополам — тап собирает из буфера
    tail = _SSETail()
    acc: dict[str, int] = {}
    cut = event.index(b'"input_tokens"')
    tail.feed(event[:cut], acc)
    assert not acc
    tail.feed(event[cut:], acc)
    assert acc["input_tokens"] == 19 and acc["output_tokens"] == 69

    # кумулятивные дельты — берём максимум
    tail.feed(
        b'data: {"type":"message_delta","delta":{},'
        b'"usage":{"input_tokens":20,"output_tokens":5}}\n\n',
        acc,
    )
    assert acc["input_tokens"] == 20 and acc["output_tokens"] == 69


def test_strip_prompt_cache_key():
    stripped = _strip_prompt_cache_key(_body(prompt_cache_key="kill-me"))
    assert stripped is not None and b"prompt_cache_key" not in stripped
    assert json.loads(stripped)["model"] == "har-x"
    assert _strip_prompt_cache_key(_body()) is None
    assert _strip_prompt_cache_key(b"not json") is None


async def test_accumulate_adds_delta_to_open_run(_test_db):
    maker = async_sessionmaker(_test_db, expire_on_commit=False)
    async with maker() as s:
        task_row = (
            await s.execute(
                sa.text(
                    "INSERT INTO task (id, project_id, code, task_type_id, title, description_md, "
                    "status_key, flow_version_id, priority, author_id) "
                    "SELECT gen_random_uuid(), p.id, 'AH-BR', t.id, 'Т', '', 'todo', fv.id, "
                    "'medium', u.id FROM project p, task_type t, flow_version fv, \"user\" u "
                    "WHERE p.mnemonic='AH' AND t.key='common_task' AND fv.task_type_id = t.id "
                    "AND fv.is_current AND u.name='Алексей' LIMIT 1 RETURNING id"
                )
            )
        ).scalar_one()
        agent = (
            await s.execute(sa.text("SELECT id FROM \"user\" WHERE name='Алексей' LIMIT 1"))
        ).scalar_one()
        run = TaskRun(
            task_id=task_row, agent_id=agent, status_key="executing", session_id="br-tap-1"
        )
        s.add(run)
        other = (
            await s.execute(sa.text("SELECT id FROM \"user\" WHERE name <> 'Алексей' LIMIT 1"))
        ).scalar_one()
        closed = TaskRun(
            task_id=task_row,
            agent_id=other,
            status_key="failed",
            session_id="br-tap-2",
            finished_at=run.started_at,
        )
        s.add(closed)
        await s.commit()
    await _accumulate(
        "br-tap-1",
        {
            "input_tokens": 10,
            "output_tokens": 7,
            "cache_read_input_tokens": 3,
            "cache_creation_input_tokens": 2,
        },
    )
    await _accumulate(
        "br-tap-2",
        {
            "input_tokens": 99,
            "output_tokens": 99,
            "cache_read_input_tokens": 0,
            "cache_creation_input_tokens": 0,
        },
    )
    async with maker() as s:
        rows = {
            r.session_id: (r.input_tokens, r.output_tokens, r.cache_tokens)
            for r in (
                await s.execute(
                    sa.select(TaskRun).where(TaskRun.session_id.in_(("br-tap-1", "br-tap-2")))
                )
            ).scalars()
        }
        assert rows["br-tap-1"] == (10, 7, 5)
        assert rows["br-tap-2"] == (0, 0, 0)  # закрытый прогон не догоняется


async def test_bridge_route_requires_master_key(client):
    wrong = await client.post(
        "/v1/messages", json={"model": "m", "messages": []}, headers={"x-api-key": "nope"}
    )
    assert wrong.status_code == 401
    missing = await client.post("/v1/messages", json={"model": "m"})
    assert missing.status_code == 401


def test_sse_tail_combines_message_start_and_message_delta():
    """FNR-21 FR-6.1: Anthropic SSE кладёт input/cache в message_start,
    а output_tokens — в message_delta; _SSETail собирает оба события."""
    tail = _SSETail()
    acc: dict[str, int] = {}
    start_evt = (
        b"event: message_start\n"
        b'data: {"type":"message_start","message":{"id":"msg_1","usage":{'
        b'"input_tokens":1200,"cache_read_input_tokens":4500,'
        b'"cache_creation_input_tokens":300,"output_tokens":1}}}\n\n'
    )
    delta_evt = (
        b"event: message_delta\n"
        b'data: {"type":"message_delta","delta":{"stop_reason":"end_turn"},'
        b'"usage":{"output_tokens":280}}\n\n'
    )
    tail.feed(start_evt, acc)
    tail.feed(delta_evt, acc)
    tail.finalize(acc)
    assert acc == {
        "input_tokens": 1200,
        "output_tokens": 280,
        "cache_read_input_tokens": 4500,
        "cache_creation_input_tokens": 300,
    }


def test_sse_tail_parses_non_streaming_json_usage():
    tail = _SSETail()
    acc: dict[str, int] = {}
    payload = json.dumps(
        {
            "id": "msg_2",
            "type": "message",
            "usage": {
                "input_tokens": 500,
                "output_tokens": 90,
                "cache_read_input_tokens": 2000,
                "cache_creation_input_tokens": 100,
            },
        }
    ).encode()
    tail.feed(payload, acc)
    tail.finalize(acc)
    assert acc == {
        "input_tokens": 500,
        "output_tokens": 90,
        "cache_read_input_tokens": 2000,
        "cache_creation_input_tokens": 100,
    }


async def test_accumulate_updates_last_context_tokens_and_run_id(_test_db):
    maker = async_sessionmaker(_test_db, expire_on_commit=False)
    async with maker() as s:
        task_row = (
            await s.execute(
                sa.text(
                    "INSERT INTO task (id, project_id, code, task_type_id, title, description_md, "
                    "status_key, flow_version_id, priority, author_id) "
                    "SELECT gen_random_uuid(), p.id, 'AH-CTX', t.id, 'Т', '', 'todo', fv.id, "
                    "'medium', u.id FROM project p, task_type t, flow_version fv, \"user\" u "
                    "WHERE p.mnemonic='AH' AND t.key='common_task' AND fv.task_type_id = t.id "
                    "AND fv.is_current AND u.name='Алексей' LIMIT 1 RETURNING id"
                )
            )
        ).scalar_one()
        agent = (
            await s.execute(sa.text("SELECT id FROM \"user\" WHERE name='Алексей' LIMIT 1"))
        ).scalar_one()
        run = TaskRun(task_id=task_row, agent_id=agent, status_key="executing", session_id=None)
        s.add(run)
        await s.commit()
        run_id = str(run.id)

    # Ход 1: корреляция по x-harness-run-id даже при session_id=None
    await _accumulate(
        None,
        {
            "input_tokens": 1000,
            "output_tokens": 200,
            "cache_read_input_tokens": 8000,
            "cache_creation_input_tokens": 500,
        },
        run_id=run_id,
    )
    # Ход 2: контекст вырос до 14000, суммарные токены копятся
    await _accumulate(
        None,
        {
            "input_tokens": 2000,
            "output_tokens": 300,
            "cache_read_input_tokens": 12000,
            "cache_creation_input_tokens": 0,
        },
        run_id=run_id,
    )
    async with maker() as s:
        row = await s.get(TaskRun, run.id)
        assert row is not None
        assert (row.input_tokens, row.output_tokens, row.cache_tokens) == (3000, 500, 20500)
        assert row.last_context_tokens == 14000


async def test_anthropic_proxy_auth_and_not_found(client):
    bad = await client.post(
        "/v1/anthropic/11111111-1111-1111-1111-111111111111/v1/messages",
        json={"model": "m", "messages": []},
        headers={"x-api-key": "wrong"},
    )
    assert bad.status_code == 401
    not_found = await client.post(
        "/v1/anthropic/11111111-1111-1111-1111-111111111111/v1/messages",
        json={"model": "m", "messages": []},
        headers={"x-api-key": "sk-harness-bridge"},
    )
    assert not_found.status_code == 404


async def test_accumulate_clamps_context_to_cap(_test_db):
    """Кумулятивный usage от провайдера (инцидент 21.12.2026): ctx 4.2M при
    окне 200000 — колонка держит потолок окна, а не сумму расхода."""
    from daemon.checks import run_check  # noqa: F401 — маркер окружения тестов

    maker = async_sessionmaker(_test_db, expire_on_commit=False)
    async with maker() as s:
        task_row = (
            await s.execute(
                sa.text(
                    "INSERT INTO task (id, project_id, code, task_type_id, title, description_md, "
                    "status_key, flow_version_id, priority, author_id) "
                    "SELECT gen_random_uuid(), p.id, 'AH-CAP', t.id, 'Т', '', 'todo', fv.id, "
                    "'medium', u.id FROM project p, task_type t, flow_version fv, \"user\" u "
                    "WHERE p.mnemonic='AH' AND t.key='common_task' AND fv.task_type_id = t.id "
                    "AND fv.is_current AND u.name='Алексей' LIMIT 1 RETURNING id"
                )
            )
        ).scalar_one()
        agent = (
            await s.execute(sa.text("SELECT id FROM \"user\" WHERE name='Алексей' LIMIT 1"))
        ).scalar_one()
        run = TaskRun(task_id=task_row, agent_id=agent, status_key="executing", session_id="cap-1")
        s.add(run)
        await s.commit()
        rid = str(run.id)

    await _accumulate(
        None,
        {"input_tokens": 103000, "cache_read_input_tokens": 4070000},
        run_id=rid,
        ctx_cap=200000,
    )
    await _accumulate(
        None, {"input_tokens": 5000, "cache_read_input_tokens": 90000}, run_id=rid, ctx_cap=200000
    )
    async with maker() as s:
        row = (
            await s.execute(
                sa.text(
                    "SELECT input_tokens, cache_tokens, last_context_tokens "
                    "FROM task_run WHERE id = :r"
                ),
                {"r": rid},
            )
        ).first()
    inp, cache, ctx = row
    assert ctx == 200000  # кумулятивные 4.17M зажаты окном
    assert inp == 108000 and cache == 4160000  # расход копится как был


async def test_stream_forward_cuts_silent_provider(monkeypatch):
    """25.12: провайдер начал стрим и замолчал — CLI ждал вечно, демон гасил
    прогон по turn_idle через 10 мин (13 прогонов / 22M). Прокси обрывает
    поток после BRIDGE_READ_TIMEOUT_SECONDS тишины: CLI видит обрыв и
    повторяет запрос сам."""
    import asyncio

    import httpx
    import pytest
    from api.controllers import bridge

    async def silent_after_start(reader, writer):
        await reader.readuntil(b"\r\n\r\n")
        writer.write(
            b"HTTP/1.1 200 OK\r\ncontent-type: text/event-stream\r\n"
            b"transfer-encoding: chunked\r\n\r\nd\r\nevent: ping\n\n\r\n"
        )
        await writer.drain()
        await asyncio.sleep(30)

    server = await asyncio.start_server(silent_after_start, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    monkeypatch.setenv("BRIDGE_READ_TIMEOUT_SECONDS", "0.3")

    class Req:
        method = "POST"

    loop = asyncio.get_running_loop()
    started = loop.time()
    try:
        resp = await bridge._stream_forward(
            Req(), f"http://127.0.0.1:{port}/v1/messages", {}, b"{}", False, None, None
        )
        chunks = []
        with pytest.raises(httpx.ReadTimeout):
            async for chunk in resp.body_iterator:
                chunks.append(chunk)
    finally:
        server.close()
    assert chunks == [b"event: ping\n\n"]
    assert loop.time() - started < 5


async def test_stream_forward_unreachable_provider_returns_504(monkeypatch):
    """Провайдер не принял соединение — честный 504 вместо исключения в ASGI."""
    import socket

    from api.controllers import bridge

    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()

    class Req:
        method = "POST"

    resp = await bridge._stream_forward(
        Req(), f"http://127.0.0.1:{port}/v1/messages", {}, b"{}", False, None, None
    )
    assert resp.status_code == 504
