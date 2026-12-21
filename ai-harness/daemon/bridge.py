"""Мост LiteLLM: прогоны агентов через openai-подключения (Шаг 1 мультипротокола).

Claude Agent SDK говорит только Anthropic-протоколом; LiteLLM-сайдкар принимает
/v1/messages и переводит в chat/completions целевого провайдера (Google AI
Studio, OpenRouter, Groq, vLLM, Ollama). Демон рендерит конфиг маршрутов из
таблицы подключений; ключ провайдера живёт только внутри моста — SDK-процесс
его не видит. Изменение подключений → перезапись конфига + рестарт сайдкара
(редкое событие; in-flight openai-прогоны через мост при этом рвутся —
плановая цена синхронизации, ретрай-лестница демона их подхватывает).

Окружение демона: LITELLM_URL (адрес сайдкара для SDK), LITELLM_MASTER_KEY
(ключ моста для SDK), BRIDGE_CONFIG_PATH (куда писать config.yaml),
BRIDGE_CONTAINER (имя контейнера сайдкара для рестарта).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import subprocess

import sqlalchemy as sa
from repository.models import Connection
from sqlalchemy.ext.asyncio import AsyncSession

log = logging.getLogger("daemon")

MODEL_PREFIX = "har-"
CONFIG_PATH = os.getenv("BRIDGE_CONFIG_PATH", "/app/bridge-config/config.yaml")
BRIDGE_CONTAINER = os.getenv("BRIDGE_CONTAINER", "ai-harness-litellm")
# живая БД: только её демон управляет мостом (FNR_18 — см. docstring sync_bridge)
LIVE_DB = os.getenv("DAEMON_LIVE_DB", "ai_harness")


def bridge_model_name(conn_id: str, model: str, *, is_default: bool = True) -> str:
    """Имя маршрута в LiteLLM: для базовой модели подключения — `har-<id8>`,
    для дополнительных моделей (fast_model или override в профиле агента) —
    `har-<id8>-<sha256[:6]>` (FNR-21 FR-7)."""
    base = f"{MODEL_PREFIX}{str(conn_id)[:8]}"
    if is_default or not model:
        return base
    suffix = hashlib.sha256(model.encode("utf-8")).hexdigest()[:6]
    return f"{base}-{suffix}"


def render_config(rows: list[tuple]) -> str:
    """config.yaml сайдкара. JSON — валидный YAML (без зависимости pyyaml).

    Принимает 4-кортежи `(cid, url, model, token)` (маршрут `har-<id8>`) или
    5-кортежи `(cid, url, model, token, route_name)` для дополнительных моделей
    (fast_model / ролевой override модели, FNR-21 FR-7).
    api_base без хвостового слэша; use_chat_completions_url_for_anthropic_
    messages возвращает путь на chat/completions; additional_drop_params режет
    prompt_cache_key на уровне модели (СТ FNR-19 4.2.2)."""
    model_list = []
    seen_names: set[str] = set()
    for row in rows:
        if len(row) == 5:
            cid, url, model, token, route_name = row
        else:
            cid, url, model, token = row
            route_name = bridge_model_name(cid, model, is_default=True)
        if route_name in seen_names:
            continue
        seen_names.add(route_name)
        model_list.append(
            {
                "model_name": route_name,
                "litellm_params": {
                    "model": f"openai/{model}",
                    "api_base": (url or "").rstrip("/"),
                    "api_key": token,
                    "additional_drop_params": ["prompt_cache_key"],
                },
            }
        )
    doc = {
        "model_list": model_list,
        "litellm_settings": {
            "drop_params": True,
            "use_chat_completions_url_for_anthropic_messages": True,
        },
    }
    return json.dumps(doc, ensure_ascii=False, indent=2)


async def sync_bridge(session: AsyncSession) -> str | None:
    """Рендер config.yaml по openai-подключениям (включая fast_model и
    переопределения моделей в профилях агентов, FNR-21 FR-7); при изменении —
    рестарт сайдкара. Возвращает 'rendered', если конфиг перезаписан, иначе None.

    ТОЛЬКО ЖИВАЯ БАЗА (FNR_18)."""
    dbname = (await session.execute(sa.text("SELECT current_database()"))).scalar_one()
    if dbname != LIVE_DB:
        return None
    conns = (
        (await session.execute(sa.select(Connection).where(Connection.protocol == "openai")))
        .scalars()
        .all()
    )
    from repository.models import AgentProfile
    from usecase.settings.connections import get_decrypted_token

    active_conn = (
        await session.execute(sa.select(Connection).where(Connection.is_active.is_(True)).limit(1))
    ).scalar_one_or_none()
    active_id = str(active_conn.id) if active_conn else None

    # собираем ролевые override-модели агентов, ссылающихся на openai-подключения
    extra_by_conn: dict[str, set[str]] = {}
    profiles = (
        await session.execute(
            sa.select(AgentProfile.connection_id, AgentProfile.model).where(
                AgentProfile.model.is_not(None)
            )
        )
    ).all()
    for p_cid, p_model in profiles:
        m = (p_model or "").strip()
        if not m:
            continue
        target_cid = str(p_cid) if p_cid else active_id
        if target_cid:
            extra_by_conn.setdefault(target_cid, set()).add(m)

    rows: list[tuple] = []
    for c in conns:
        try:
            token = await get_decrypted_token(session, c)
        except Exception as err:  # noqa: BLE001 — один битый токен не роняет мост
            log.warning("мост LiteLLM: нечитаемый токен подключения %s (%s)", c.name, err)
            continue
        cid = str(c.id)
        base_model = (c.model or "").strip()
        rows.append((cid, c.url or "", base_model, token, bridge_model_name(cid, base_model)))
        extras = set(extra_by_conn.get(cid, set()))
        fast = (getattr(c, "fast_model", None) or "").strip()
        if fast and fast != base_model:
            extras.add(fast)
        for m in sorted(extras):
            if m and m != base_model:
                route = bridge_model_name(cid, m, is_default=False)
                rows.append((cid, c.url or "", m, token, route))
    rendered = render_config(rows)
    digest = hashlib.sha256(rendered.encode()).hexdigest()
    stored = (
        await session.execute(
            sa.text("SELECT value FROM app_setting WHERE key='bridge:render_hash'")
        )
    ).scalar_one_or_none()
    if stored == digest:
        return None
    os.makedirs(os.path.dirname(CONFIG_PATH), exist_ok=True)
    with open(CONFIG_PATH, "w", encoding="utf-8") as fh:
        fh.write(rendered)
    # рестарт сайдкара — вне event loop: блокирующий subprocess.run на 120 c
    # замораживал весь тик демона (SSE, пульсы, итерации параллельных агентов)
    await asyncio.to_thread(
        subprocess.run, ["docker", "restart", BRIDGE_CONTAINER], check=True, timeout=120
    )
    await session.execute(
        sa.text(
            "INSERT INTO app_setting (key, value) VALUES ('bridge:render_hash', :h) "
            "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value"
        ),
        {"h": digest},
    )
    await session.commit()
    log.info("мост LiteLLM: конфиг перезаписан, сайдкар %s перезапущен", BRIDGE_CONTAINER)
    return "rendered"
