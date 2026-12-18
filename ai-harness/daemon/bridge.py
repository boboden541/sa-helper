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


def render_config(rows: list[tuple[str, str, str, str]]) -> str:
    """config.yaml сайдкара. JSON — валидный YAML (без зависимости pyyaml).

    model_name = har-<id8> — точное имя, SDK присылает его в ANTHROPIC_MODEL;
    openai/<model> — целевая модель; drop_params не роняет запрос на
    антропик-специфичных параметрах SDK (thinking и пр.).
    api_base без хвостового слэша; use_chat_completions_url_for_anthropic_
    messages — переводчик /v1/messages этой версии LiteLLM по умолчанию уходит
    в OpenAI Responses API (/responses), которого у Google AI Studio нет (404):
    флаг возвращает путь на chat/completions (живой разбор 09.11.2026).
    additional_drop_params в litellm_params КАЖДОЙ модели: адаптер /v1/messages
    этой версии выводит prompt_cache_key из metadata.user_id и жёстко
    подставляет его в chat/completions (transformation.py:1034, мимо
    drop_params) — провайдеры вида Google AI Studio отвечают 400 «Unknown
    name prompt_cache_key»; срез работает только на уровне модели (глобальный
    ключ не действует — живой разбор 18.12, СТ FNR-19 4.2.2)."""
    doc = {
        "model_list": [
            {
                "model_name": f"{MODEL_PREFIX}{cid[:8]}",
                "litellm_params": {
                    "model": f"openai/{model}",
                    "api_base": (url or "").rstrip("/"),
                    "api_key": token,
                    "additional_drop_params": ["prompt_cache_key"],
                },
            }
            for cid, url, model, token in rows
        ],
        "litellm_settings": {
            "drop_params": True,
            "use_chat_completions_url_for_anthropic_messages": True,
        },
    }
    return json.dumps(doc, ensure_ascii=False, indent=2)


async def sync_bridge(session: AsyncSession) -> str | None:
    """Рендер config.yaml по openai-подключениям; при изменении — рестарт
    сайдкара. Возвращает 'rendered', если конфиг перезаписан, иначе None.

    Хэш в app_setting обновляется ТОЛЬКО после успешного рестарта: упавший
    рестарт оставит хэш старым — следующий тик повторит (сайдкар жив, конфиг
    свежий на диске, но процесс не перечитал).

    ТОЛЬКО ЖИВАЯ БАЗА (FNR_18, инцидент 13.12: веточный/песочный демон —
    python-процесс с env песка или наследованным env тестировщика — своим
    bridge-тиком рестартовал ЖИВОЙ сайдкар ai-harness-litellm, гася сессии
    живого конвейера). Веточные и песочные демоны (их БД != ai_harness)
    синхронизацию моста не выполняют вовсе."""
    dbname = (await session.execute(sa.text("SELECT current_database()"))).scalar_one()
    if dbname != LIVE_DB:
        return None
    conns = (
        (await session.execute(sa.select(Connection).where(Connection.protocol == "openai")))
        .scalars()
        .all()
    )
    from usecase.settings.connections import get_decrypted_token

    rows = []
    for c in conns:
        try:
            token = await get_decrypted_token(session, c)
        except Exception as err:  # noqa: BLE001 — один битый токен не роняет мост
            log.warning("мост LiteLLM: нечитаемый токен подключения %s (%s)", c.name, err)
            continue
        rows.append((str(c.id), c.url or "", c.model or "", token))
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
