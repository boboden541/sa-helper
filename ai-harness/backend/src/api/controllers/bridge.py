"""Узел протокола моста: стриминг-прокси SDK → LiteLLM с учётом расхода
(СТ FNR-19 4.2.2, «ветка собственного протокола моста»).

SDK-процесс прогона (claude-code CLI) ходит в LiteLLM-сайдкар напрямую, и
расход доходит до учёта только в ResultMessage при штатном завершении:
провайдеры через chat/completions отдают usage в финальном чанке стрима,
LiteLLM переносит его в финальный message_delta SSE, но claude-agent-sdk в
промежуточных сообщениях несёт заглушку с нулями — обрыв прогона остаётся с
нулевым расходом (38% прогонов живой базы невидимы по токенам, замер
15.12.2026). Хуки колбэков LiteLLM на gateway-маршруте /v1/messages не
вызываются (проверено живым прогоном 17.12 против 1.108.0) — поэтому узел
протокола наш: прокси принимает трафик SDK на /v1/*, передаёт сайдкару
без изменений и в хвосте стрима /v1/messages снимает usage финального
message_delta, сразу наращивая task_run по session_id прогона. Учёт
переживает обрыв сессии; провайдер не сообщил расход — отчёта нет
(неизвестность учёта, а не ноль, СТ 4.2.2.2 п.4). Рестарт backend рвёт
in-flight стримы — та же плановая цена, что у рестарта сайдкара (docstring
daemon/bridge.py).
"""

from __future__ import annotations

import json
import logging
import os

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
_FORWARDED_HEADERS = ("authorization", "x-api-key", "content-type", "accept", "anthropic-version")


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


class _SSETail:
    """Разбор SSE на лету: usage последнего полного message_delta в буфере
    (литермовские дельты кумулятивны — берём максимум по ключам)."""

    def __init__(self) -> None:
        self._buf = b""

    def feed(self, chunk: bytes, acc: dict[str, int]) -> None:
        self._buf += chunk
        while b"\n\n" in self._buf:
            event, self._buf = self._buf.split(b"\n\n", 1)
            found = _event_usage(event)
            if found:
                for key in _USAGE_KEYS:
                    acc[key] = max(acc.get(key, 0), found.get(key, 0))


def _event_usage(event: bytes) -> dict[str, int] | None:
    for line in event.split(b"\n"):
        if not line.startswith(b"data:"):
            continue
        try:
            payload = json.loads(line[5:].strip())
        except ValueError:
            continue
        if not isinstance(payload, dict) or payload.get("type") != "message_delta":
            continue
        usage = payload.get("usage")
        if isinstance(usage, dict) and (usage.get("input_tokens") or usage.get("output_tokens")):
            return {key: int(usage.get(key) or 0) for key in _USAGE_KEYS}
    return None


async def _accumulate(session_id: str, usage: dict[str, int]) -> None:
    """Дельта хода — на task_run прогона по session_id (незакрытые только)."""
    from database import get_sessionmaker

    cache = (usage.get("cache_read_input_tokens") or 0) + (
        usage.get("cache_creation_input_tokens") or 0
    )
    async with get_sessionmaker()() as session:
        await session.execute(
            sa.text(
                "UPDATE task_run SET input_tokens = input_tokens + :i, "
                "output_tokens = output_tokens + :o, cache_tokens = cache_tokens + :c "
                "WHERE session_id = :s AND finished_at IS NULL"
            ),
            {
                "i": usage.get("input_tokens") or 0,
                "o": usage.get("output_tokens") or 0,
                "c": cache,
                "s": session_id,
            },
        )
        await session.commit()


@router.api_route("/v1/{path:path}", methods=["POST", "GET"], include_in_schema=False)
async def bridge_proxy(request: Request, path: str):
    """Прозрачный проход SDK → LiteLLM; хвост стрима /v1/messages пополняет
    учёт расхода прогона (СТ FNR-19 4.2.2)."""
    if _client_key(request) != _master_key():
        return JSONResponse(
            {"error": {"type": "authentication_error", "message": "bridge: неверный ключ"}},
            status_code=401,
        )
    body = await request.body()
    tap = path == _TAP_PATH
    session_id = _session_from_body(body) if tap else None
    if tap:
        # prompt_cache_key от claude-code CLI адаптер LiteLLM копирует в
        # chat/completions жёстко (handler.py:674, мимо drop_params) —
        # провайдеры Google/OpenAI-совместимые его не знают и дают 400;
        # мостовые подключения — только chat/completions, ключ им не нужен
        stripped = _strip_prompt_cache_key(body)
        if stripped is not None:
            body = stripped
    headers = {k: v for k, v in request.headers.items() if k.lower() in _FORWARDED_HEADERS}
    url = f"{_litellm_url().rstrip('/')}/v1/{path}"
    client = httpx.AsyncClient(timeout=httpx.Timeout(1800.0, connect=10.0))
    upstream = await client.send(
        client.build_request("POST", url, content=body, headers=headers), stream=True
    )
    if _debug_on():
        with open("/tmp/bridge_proxy_debug.log", "a", encoding="utf-8") as fh:
            fh.write(
                f"=== {path} status={upstream.status_code} session={session_id!r} "
                f"ctype={upstream.headers.get('content-type')} ===\n"
            )
            if upstream.status_code >= 400:
                err_body = await upstream.aread()
                fh.write("ERR BODY: " + err_body.decode("utf-8", errors="replace")[:600] + "\n")
            try:
                meta = json.loads(body).get("metadata")
                fh.write("METADATA: " + json.dumps(meta, default=str)[:400] + "\n")
            except Exception:  # noqa: BLE001 — отладка не ломает поток
                pass
    tail = _SSETail()
    usage: dict[str, int] = {}

    async def pipe():
        try:
            async for chunk in upstream.aiter_bytes():
                if tap:
                    tail.feed(chunk, usage)
                yield chunk
        finally:
            if tap and session_id and (usage.get("input_tokens") or usage.get("output_tokens")):
                try:
                    await _accumulate(session_id, usage)
                except Exception:  # noqa: BLE001 — учёт не ломает поток
                    log.warning("bridge: расход не учтён (session=%s)", session_id, exc_info=True)
            await upstream.aclose()
            await client.aclose()

    return StreamingResponse(
        pipe(),
        status_code=upstream.status_code,
        media_type=upstream.headers.get("content-type", "application/json"),
    )
