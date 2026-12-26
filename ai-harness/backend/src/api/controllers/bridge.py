"""Узел протокола моста: стриминг-прокси SDK → LiteLLM / Anthropic с учётом расхода
(СТ FNR-19 4.2.2 + FNR-21 FR-6.1).

Прокси принимает трафик SDK на:
- `/v1/{path}` (OpenAI-подключения через LiteLLM-сайдкар),
- `/v1/anthropic/{conn_id}/{path}` (Anthropic-подключения напрямую к upstream-URL
  подключения, без раскрытия API-ключа провайдера процессу SDK).

На каждом запросе `/messages` снимается usage как из `message_start` (нативный
Anthropic-стрим несёт input/cache именно там), так и из `message_delta` (и из
обычного JSON-ответа без стриминга), сразу пополняя `task_run` (`input_tokens`,
`output_tokens`, `cache_tokens` и `last_context_tokens` последнего хода) по
`session_id` (или `X-Harness-Run-Id`). Учёт переживает любой обрыв сессии.
"""

from __future__ import annotations

import json
import logging
import os
import uuid

import httpx
import sqlalchemy as sa
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, StreamingResponse

log = logging.getLogger("bridge")

router = APIRouter()

_TAP_PATH = "messages"  # /v1/messages — стрим прогона; /v1/messages/count_tokens без тапа
_USAGE_KEYS = (
    "input_tokens",
    "output_tokens",
    "cache_read_input_tokens",
    "cache_creation_input_tokens",
)
_FORWARDED_HEADERS = (
    "authorization",
    "x-api-key",
    "content-type",
    "accept",
    "anthropic-version",
    "anthropic-beta",
)


def _master_key() -> str:
    return os.getenv("LITELLM_MASTER_KEY", "sk-harness-bridge")


def _litellm_url() -> str:
    return os.getenv("LITELLM_URL", "http://litellm:4000")


def _debug_on() -> bool:
    return bool(os.getenv("BRIDGE_PROXY_DEBUG"))


def _client_key(request: Request) -> str | None:
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return request.headers.get("x-api-key")


def _session_from_body(body: bytes) -> str | None:
    """session id прогона из metadata запроса. claude-code кладёт
    metadata.user_id = JSON-строка с полем session_id (совпадает с session_id
    init-события SDK, который раннер пишет в task_run.session_id)."""
    try:
        data = json.loads(body)
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    meta = data.get("metadata")
    if not isinstance(meta, dict):
        return None
    user_id = meta.get("user_id")
    if isinstance(user_id, str) and user_id.startswith("{"):
        try:
            inner = json.loads(user_id)
        except ValueError:
            inner = None
        if isinstance(inner, dict) and inner.get("session_id"):
            return str(inner["session_id"])[:64]
    if isinstance(user_id, str) and "session_" in user_id:
        tail = user_id.rsplit("session_", 1)[-1]
        if tail:
            return tail[:64]
    for key in ("session_id", "run_id"):
        if isinstance(meta.get(key), str) and meta.get(key):
            return str(meta[key])[:64]
    return None


def _strip_prompt_cache_key(body: bytes) -> bytes | None:
    """None — ключа нет (тело как было); иначе — тело без prompt_cache_key."""
    try:
        data = json.loads(body)
    except ValueError:
        return None
    if isinstance(data, dict) and "prompt_cache_key" in data:
        data.pop("prompt_cache_key")
        return json.dumps(data, ensure_ascii=False).encode("utf-8")
    return None


def _extract_usage_dict(usage: object) -> dict[str, int] | None:
    if not isinstance(usage, dict):
        return None
    found = {key: int(usage.get(key) or 0) for key in _USAGE_KEYS}
    if any(found.values()):
        return found
    return None


class _SSETail:
    """Разбор SSE на лету (message_start + message_delta) и фолбэк на JSON-тело:
    берём максимум по каждому ключу usage внутри одного запроса."""

    def __init__(self) -> None:
        self._buf = b""
        self._raw = bytearray()
        self._saw_sse = False

    def feed(self, chunk: bytes, acc: dict[str, int]) -> None:
        self._buf += chunk
        if not self._saw_sse and len(self._raw) < 262_144:
            self._raw.extend(chunk[: 262_144 - len(self._raw)])
        while b"\n\n" in self._buf or b"\r\n\r\n" in self._buf:
            sep = (
                b"\r\n\r\n"
                if b"\r\n\r\n" in self._buf
                and (
                    b"\n\n" not in self._buf
                    or self._buf.index(b"\r\n\r\n") < self._buf.index(b"\n\n")
                )
                else b"\n\n"
            )
            event, self._buf = self._buf.split(sep, 1)
            self._saw_sse = True
            found = _event_usage(event)
            if found:
                for key in _USAGE_KEYS:
                    acc[key] = max(acc.get(key, 0), found.get(key, 0))

    def finalize(self, acc: dict[str, int]) -> None:
        """Разбор остатка буфера или не-стримингового JSON-ответа."""
        if self._buf.strip():
            found = _event_usage(self._buf)
            if found:
                for key in _USAGE_KEYS:
                    acc[key] = max(acc.get(key, 0), found.get(key, 0))
        if not self._saw_sse and not any(acc.values()) and self._raw:
            try:
                payload = json.loads(self._raw)
            except ValueError:
                return
            if isinstance(payload, dict):
                found = _extract_usage_dict(payload.get("usage"))
                if found:
                    for key in _USAGE_KEYS:
                        acc[key] = max(acc.get(key, 0), found.get(key, 0))


def _event_usage(event: bytes) -> dict[str, int] | None:
    """Извлекает usage из SSE-события: message_start (Anthropic input/cache)
    или message_delta (output и кумулятивный usage LiteLLM)."""
    best: dict[str, int] | None = None
    for line in event.split(b"\n"):
        line = line.rstrip(b"\r")
        if not line.startswith(b"data:"):
            continue
        try:
            payload = json.loads(line[5:].strip())
        except ValueError:
            continue
        if not isinstance(payload, dict):
            continue
        etype = payload.get("type")
        found = None
        if etype == "message_delta":
            found = _extract_usage_dict(payload.get("usage"))
        elif etype == "message_start":
            msg = payload.get("message")
            if isinstance(msg, dict):
                found = _extract_usage_dict(msg.get("usage"))
        if found:
            if best is None:
                best = dict(found)
            else:
                for key in _USAGE_KEYS:
                    best[key] = max(best[key], found[key])
    return best


async def _accumulate(
    session_id: str | None,
    usage: dict[str, int],
    run_id: str | None = None,
    ctx_cap: int = 200000,
) -> None:
    """Дельта хода — на task_run (незакрытые только): накопительно input/output/cache
    + заполненность контекста последнего хода (last_context_tokens).

    ctx_cap — окно контекста подключения (инцидент 21.12.2026): часть провайдеров
    шлёт в usage кумулятивные значения, без потолка колонка раздувалась до суммы
    расхода (4M вместо ~100K) — watermark-порог слеп."""
    from database import get_sessionmaker

    inp = usage.get("input_tokens") or 0
    out = usage.get("output_tokens") or 0
    cache = (usage.get("cache_read_input_tokens") or 0) + (
        usage.get("cache_creation_input_tokens") or 0
    )
    ctx_tokens = inp + cache
    if not (inp or out or cache):
        return
    async with get_sessionmaker()() as session:
        updated = 0
        if run_id:
            try:
                rid = uuid.UUID(str(run_id))
            except ValueError:
                rid = None
            if rid is not None:
                res = await session.execute(
                    sa.text(
                        "UPDATE task_run SET input_tokens = input_tokens + :i, "
                        "output_tokens = output_tokens + :o, cache_tokens = cache_tokens + :c, "
                        "last_context_tokens = "
                        "GREATEST(COALESCE(last_context_tokens, 0), "
                        "LEAST(CAST(:ctx AS integer), CAST(:cap AS integer))) "
                        "WHERE id = :r AND finished_at IS NULL"
                    ),
                    {
                        "i": inp,
                        "o": out,
                        "c": cache,
                        "ctx": ctx_tokens,
                        "cap": ctx_cap,
                        "r": rid,
                    },
                )
                updated = res.rowcount or 0
        if not updated and session_id:
            await session.execute(
                sa.text(
                    "UPDATE task_run SET input_tokens = input_tokens + :i, "
                    "output_tokens = output_tokens + :o, cache_tokens = cache_tokens + :c, "
                    "last_context_tokens = "
                    "GREATEST(COALESCE(last_context_tokens, 0), "
                    "LEAST(CAST(:ctx AS integer), CAST(:cap AS integer))) "
                    "WHERE session_id = :s AND finished_at IS NULL"
                ),
                {
                    "i": inp,
                    "o": out,
                    "c": cache,
                    "ctx": ctx_tokens,
                    "cap": ctx_cap,
                    "s": session_id,
                },
            )
        await session.commit()


async def _resolve_anthropic_upstream(conn_id: str) -> tuple[str, str, int] | None:
    """Возвращает (url, decrypted_token, окно контекста) или None."""
    from database import get_sessionmaker
    from repository.models import Connection
    from usecase.settings.connections import get_decrypted_token

    try:
        cid = uuid.UUID(conn_id)
    except ValueError:
        return None
    async with get_sessionmaker()() as session:
        conn = await session.get(Connection, cid)
        if conn is None or conn.protocol != "anthropic" or not conn.url:
            return None
        token = await get_decrypted_token(session, conn)
        ctx_window = int(getattr(conn, "context_window_tokens", None) or 200000)
        return conn.url.rstrip("/"), token, ctx_window


def _read_timeout() -> float:
    """Тишина провайдера, после которой поток обрывается. CLI агента на обрыв
    повторяет запрос сам (проверено на заглушке: 15 с тишины → повтор → ответ),
    а на зависание без обрыва ждёт вечно — свой сторож CLI с этим
    провайдером не срабатывал. 25.12: 13 прогонов (22M) ждали молчащую модель
    по 10 мин до turn_idle демона. Максимум честной паузы модели на живых
    данных — 187 с, отсюда 240 по умолчанию."""
    try:
        return max(1.0, float(os.getenv("BRIDGE_READ_TIMEOUT_SECONDS", "240")))
    except ValueError:
        return 240.0


async def _stream_forward(
    request: Request,
    upstream_url: str,
    headers: dict[str, str],
    body: bytes,
    tap: bool,
    session_id: str | None,
    run_id: str | None,
    ctx_cap: int = 200000,
):
    client = httpx.AsyncClient(timeout=httpx.Timeout(1800.0, connect=10.0, read=_read_timeout()))
    try:
        upstream = await client.send(
            client.build_request(request.method, upstream_url, content=body, headers=headers),
            stream=True,
        )
    except (httpx.TimeoutException, httpx.TransportError) as err:
        await client.aclose()
        log.warning("bridge: провайдер не ответил (%s, run=%s)", type(err).__name__, run_id)
        return JSONResponse(
            {"type": "error", "error": {"type": "api_error", "message": f"bridge: {err!r}"}},
            status_code=504,
        )
    if _debug_on():
        with open("/tmp/bridge_proxy_debug.log", "a", encoding="utf-8") as fh:
            fh.write(
                f"=== {upstream_url} status={upstream.status_code} session={session_id!r} "
                f"run={run_id!r} ctype={upstream.headers.get('content-type')} ===\n"
            )
            if upstream.status_code >= 400:
                err_body = await upstream.aread()
                fh.write("ERR BODY: " + err_body.decode("utf-8", errors="replace")[:600] + "\n")
    tail = _SSETail()
    usage: dict[str, int] = {}

    async def pipe():
        try:
            async for chunk in upstream.aiter_bytes():
                if tap:
                    tail.feed(chunk, usage)
                yield chunk
        except httpx.ReadTimeout:
            # обрыв ответа клиенту — CLI видит разорванный поток и повторяет
            log.warning(
                "bridge: провайдер молчит %.0f с — поток оборван (run=%s)",
                _read_timeout(),
                run_id,
            )
            raise
        finally:
            if tap:
                tail.finalize(usage)
            if tap and (session_id or run_id) and any(usage.values()):
                try:
                    await _accumulate(session_id, usage, run_id=run_id)
                except Exception:  # noqa: BLE001 — учёт не ломает поток
                    log.warning(
                        "bridge: расход не учтён (session=%s run=%s)",
                        session_id,
                        run_id,
                        exc_info=True,
                    )
            await upstream.aclose()
            await client.aclose()

    return StreamingResponse(
        pipe(),
        status_code=upstream.status_code,
        media_type=upstream.headers.get("content-type", "application/json"),
    )


@router.api_route(
    "/v1/anthropic/{conn_id}/{path:path}", methods=["POST", "GET"], include_in_schema=False
)
async def anthropic_proxy(request: Request, conn_id: str, path: str):
    """Прозрачный прокси SDK → Anthropic-совместимый провайдер (Anthropic, z.ai и др.)
    с честным учётом токенов и last_context_tokens на каждом ходе (FNR-21 FR-6.1)."""
    if _client_key(request) != _master_key():
        return JSONResponse(
            {"error": {"type": "authentication_error", "message": "bridge: неверный ключ"}},
            status_code=401,
        )
    resolved = await _resolve_anthropic_upstream(conn_id)
    if resolved is None:
        return JSONResponse(
            {"error": {"type": "not_found_error", "message": "bridge: подключение не найдено"}},
            status_code=404,
        )
    base_url, token, ctx_cap = resolved
    body = await request.body()
    # путь SDK может приходить как "v1/messages" или "messages" в зависимости от base_url
    clean_path = path.lstrip("/")
    if clean_path.startswith("v1/"):
        clean_path = clean_path[3:]
    tap = clean_path == _TAP_PATH
    session_id = _session_from_body(body) if tap else None
    run_id = request.headers.get("x-harness-run-id")
    headers = {
        k: v
        for k, v in request.headers.items()
        if k.lower() in _FORWARDED_HEADERS and k.lower() not in ("authorization", "x-api-key")
    }
    if token.startswith("sk-ant-api"):
        headers["x-api-key"] = token
    elif token.startswith("sk-ant-oat"):
        headers["authorization"] = f"Bearer {token}"
    else:
        headers["x-api-key"] = token
        headers["authorization"] = f"Bearer {token}"
    if base_url.endswith("/v1/messages"):
        base_url = base_url[: -len("/v1/messages")]
    elif base_url.endswith("/v1"):
        base_url = base_url[: -len("/v1")]
    query = f"?{request.url.query}" if request.url.query else ""
    upstream_url = f"{base_url}/v1/{clean_path}{query}"
    return await _stream_forward(
        request, upstream_url, headers, body, tap, session_id, run_id, ctx_cap=ctx_cap
    )


@router.api_route("/v1/{path:path}", methods=["POST", "GET"], include_in_schema=False)
async def bridge_proxy(request: Request, path: str):
    """Прозрачный проход SDK → LiteLLM; хвост стрима /v1/messages пополняет
    учёт расхода прогона (СТ FNR-19 4.2.2 + FNR-21 FR-6.1)."""
    if _client_key(request) != _master_key():
        return JSONResponse(
            {"error": {"type": "authentication_error", "message": "bridge: неверный ключ"}},
            status_code=401,
        )
    body = await request.body()
    tap = path == _TAP_PATH
    session_id = _session_from_body(body) if tap else None
    run_id = request.headers.get("x-harness-run-id")
    if tap:
        # prompt_cache_key от claude-code CLI адаптер LiteLLM копирует в
        # chat/completions жёстко (handler.py:674, мимо drop_params) —
        # провайдеры Google/OpenAI-совместимые его не знают и дают 400;
        # мостовые подключения — только chat/completions, ключ им не нужен
        stripped = _strip_prompt_cache_key(body)
        if stripped is not None:
            body = stripped
    headers = {k: v for k, v in request.headers.items() if k.lower() in _FORWARDED_HEADERS}
    query = f"?{request.url.query}" if request.url.query else ""
    url = f"{_litellm_url().rstrip('/')}/v1/{path}{query}"
    return await _stream_forward(request, url, headers, body, tap, session_id, run_id)
