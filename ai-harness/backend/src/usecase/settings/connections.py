"""Подключения ИИ-провайдеров: CRUD, проверка без сохранения, активное (СТ §4.4.2)."""

from __future__ import annotations

import uuid

import sqlalchemy as sa
from config import get_settings
from domain.model.validators import DomainError
from sqlalchemy.ext.asyncio import AsyncSession


def _crypto_key() -> bytes:
    try:
        return get_settings().token_key_bytes
    except RuntimeError as err:
        raise DomainError(
            "Шифрование токенов не настроено: задайте AI_HARNESS_TOKEN_KEY в ai-harness/.env",
            tech=str(err),
        )


from infrastructure.crypto.aesgcm import decrypt_token, encrypt_token, token_mask
from repository.models import Connection, ProviderPreset

REQUIRED = ("name", "url", "model", "token")


def _clean_context_window(raw) -> int:
    if raw is None or raw == "":
        return 200000
    try:
        val = int(raw)
    except (TypeError, ValueError):
        raise DomainError(
            "Окно контекста: целое число токенов (4096–2000000)",
            field="contextWindowTokens",
        )
    if not (4096 <= val <= 2_000_000):
        raise DomainError(
            "Окно контекста: допустимый диапазон 4096–2000000 токенов",
            field="contextWindowTokens",
        )
    return val


async def create_connection(session: AsyncSession, data: dict) -> Connection:
    for field in REQUIRED:
        if not data.get(field):
            raise DomainError(f"Не заполнено обязательное поле: {field}", field=field)
    if data.get("protocol") not in ("openai", "anthropic"):
        raise DomainError("Протокол: openai или anthropic", field="protocol")
    if (
        await session.execute(
            sa.select(sa.func.count())
            .select_from(Connection)
            .where(Connection.name == data["name"])
        )
    ).scalar_one():
        raise DomainError(f"Подключение с именем {data['name']!r} уже есть", field="name")

    fast_model = (data.get("fast_model") or "").strip()[:128] or None
    ctx_window = _clean_context_window(data.get("context_window_tokens"))

    conn = Connection(
        name=data["name"],
        protocol=data["protocol"],
        url=data["url"],
        model=data["model"],
        fast_model=fast_model,
        context_window_tokens=ctx_window,
        token_encrypted=encrypt_token(_crypto_key(), data["token"]),
        token_tail=token_mask(data["token"]),
        check_status="unchecked",
    )
    session.add(conn)
    await session.commit()
    return conn


async def update_connection(
    session: AsyncSession, connection_id: uuid.UUID, fields: dict
) -> Connection:
    conn = await session.get(Connection, connection_id)
    if conn is None:
        raise DomainError("Подключение не найдено")
    for field in ("name", "url", "model", "protocol"):
        if field in fields and fields[field]:
            setattr(conn, field, fields[field])
    if "fast_model" in fields:
        conn.fast_model = (fields["fast_model"] or "").strip()[:128] or None
    if "context_window_tokens" in fields and fields["context_window_tokens"] is not None:
        conn.context_window_tokens = _clean_context_window(fields["context_window_tokens"])
    if fields.get("token"):
        conn.token_encrypted = encrypt_token(_crypto_key(), fields["token"])
        conn.token_tail = token_mask(fields["token"])
        conn.check_status = "unchecked"
    await session.commit()
    return conn


async def delete_connection(session: AsyncSession, connection_id: uuid.UUID) -> None:
    conn = await session.get(Connection, connection_id)
    if conn is None:
        raise DomainError("Подключение не найдено")
    if conn.is_active:
        raise DomainError("Активное подключение нельзя удалить, пока не выбрано другое")
    await session.delete(conn)
    await session.commit()


async def activate_connection(session: AsyncSession, connection_id: uuid.UUID) -> None:
    conn = await session.get(Connection, connection_id)
    if conn is None:
        raise DomainError("Подключение не найдено")
    await session.execute(sa.update(Connection).values(is_active=False))
    conn.is_active = True
    conn.check_status = "active"
    await session.commit()


async def get_decrypted_token(session: AsyncSession, conn: Connection) -> str:
    """Расшифровка ТОЛЬКО на момент вызова провайдера (решение 3.1-12)."""
    return decrypt_token(_crypto_key(), conn.token_encrypted)


async def check_connection(session: AsyncSession, data: dict) -> dict:
    """«Проверить» без сохранения: URL → токен → пробный запрос модели (ФТ-ah-60).

    Ошибки в два слоя: message человеку, techDetail копируется (ФТ-ah-61).
    """
    import httpx

    protocol = data.get("protocol")
    url = (data.get("url") or "").rstrip("/")
    token = data.get("token") or ""
    model = data.get("model") or ""
    if not url or not token or not model:
        raise DomainError("Для проверки нужны URL, токен и модель", field="url")

    try:
        async with httpx.AsyncClient(timeout=15) as client:
            if protocol == "anthropic":
                r = await client.post(
                    f"{url}/v1/messages",
                    headers={
                        "x-api-key": token,
                        "anthropic-version": "2023-06-01",
                        "content-type": "application/json",
                    },
                    json={
                        "model": model,
                        "max_tokens": 1,
                        "messages": [{"role": "user", "content": "ping"}],
                    },
                )
            else:
                # настоящая генерация, а не GET /models: справочник моделей
                # отвечает и с нерабочим токеном — «Проверить» обязано ловить
                # реальные отказы (анализ 09.11: «active» при мёртвом подключении)
                r = await client.post(
                    f"{url}/chat/completions",
                    headers={
                        "Authorization": f"Bearer {token}",
                        "content-type": "application/json",
                    },
                    json={
                        "model": model,
                        "max_tokens": 512,
                        "messages": [{"role": "user", "content": "ping"}],
                    },
                )
    except httpx.HTTPError as err:
        raise DomainError(
            "Не удалось связаться с провайдером. Проверьте адрес и сеть", tech=repr(err)
        )

    if r.status_code in (401, 403):
        raise DomainError(
            "Провайдер отклонил токен. Проверьте API-ключ и его права",
            tech=f"HTTP {r.status_code}: {r.text[:300]}",
        )
    if r.status_code == 404:
        raise DomainError(
            "Метод API не найден. Проверьте URL и выбранный протокол",
            tech=f"HTTP 404: {r.text[:300]}",
        )
    if r.status_code == 429:
        raise DomainError(
            "Лимит запросов исчерпан. Подождите или проверьте квоту токена", tech="HTTP 429"
        )
    if r.status_code >= 500:
        raise DomainError(
            "Провайдер временно недоступен. Повторите проверку позже", tech=f"HTTP {r.status_code}"
        )
    if r.status_code >= 400:
        raise DomainError(
            "Провайдер не принял запрос", tech=f"HTTP {r.status_code}: {r.text[:300]}"
        )
    return {"ok": True, "message": "Подключение успешно"}


async def list_presets(session: AsyncSession) -> list[ProviderPreset]:
    return list(
        (await session.execute(sa.select(ProviderPreset).order_by(ProviderPreset.name))).scalars()
    )
