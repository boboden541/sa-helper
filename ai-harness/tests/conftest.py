"""Общие фикстуры: тестовая БД (миграции + seed), клиент API, очистка между тестами."""

from __future__ import annotations

import asyncio
import base64
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend" / "src"))
sys.path.insert(0, str(ROOT))

# Тесты создают временные git-репозитории; унаследованный GIT_DIR (хук git,
# связанная рабочая копия) направлял их команды в настоящий репозиторий:
# 27.12.2026 pre-push сдвинул main и испортил конфиг. Окружение git — только своё.
GIT_ENV_VARS = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_COMMON_DIR",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_PREFIX",
)
for _var in GIT_ENV_VARS:
    os.environ.pop(_var, None)

# Креды переопределяются окружением (TEST_DATABASE_URL); дефолт — локальный
# docker compose (постгрес на 5433, юзер/пароль из переменных compose).
# Имя БД выводится из URL: раньше константа и URL расходились, и переопределение
# URL давало drop одной базы, а engine — другой (параллельный прогон двух
# наборов на одном postgres падал ObjectInUse, 04.11.2026)
TEST_URL = os.environ.get(
    "TEST_DATABASE_URL", "postgresql+asyncpg://harness:harness@localhost:5433/ai_harness_test"
)
TEST_DB = TEST_URL.rsplit("/", 1)[-1]
os.environ["DATABASE_URL"] = TEST_URL
# Admin-DSN для drop/create тестовой БД — хост выводится из TEST_DATABASE_URL:
# раньше localhost был захардкожен, и прогон из контейнера агента против
# host.docker.internal ронял фикстуру на первом же connect (08.12.2026)
ADMIN_URL = TEST_URL.replace("+asyncpg", "").rsplit("/", 1)[0] + "/ai_harness"
# Валидный ключ (не пустой!): иначе активное подключение, оставленное
# backend-тестами провайдеров, роняло расшифровку в daemon-тестах, которые
# идут позже (сама расшифровка работает — ключ фиксированный на процесс)
os.environ.setdefault(
    "AI_HARNESS_TOKEN_KEY", base64.b64encode(b"harness-test-token-key-32-bytes!").decode()
)

import sqlalchemy as sa  # noqa: E402
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine  # noqa: E402


@pytest.fixture(scope="session")
async def _test_db():
    """Создаёт тестовую БД, накатывает миграции, наполняет seed'ом."""
    import asyncpg

    admin = await asyncpg.connect(ADMIN_URL)
    await admin.execute(f'DROP DATABASE IF EXISTS "{TEST_DB}"')
    await admin.execute(f'CREATE DATABASE "{TEST_DB}"')
    await admin.close()

    from alembic import command
    from alembic.config import Config

    alembic_cfg = Config(str(ROOT / "alembic.ini"))
    os.environ["TEST_DATABASE_URL"] = TEST_URL
    # alembic запускает собственный event loop — выполняем в отдельном потоке
    await asyncio.to_thread(command.upgrade, alembic_cfg, "head")

    from database import dispose_engine

    from db.seeds.seed_dev import seed

    await seed()  # DATABASE_URL указывает на тестовую БД

    engine = create_async_engine(TEST_URL)
    yield engine
    await dispose_engine()
    await engine.dispose()

    admin = await asyncpg.connect(ADMIN_URL)
    await admin.execute(f'DROP DATABASE IF EXISTS "{TEST_DB}"')
    await admin.close()


@pytest.fixture
async def engine(_test_db):
    return _test_db


# Единый список операционных таблиц для изоляции тестов. Один источник правды:
# раньше список дублировался в session- и client-фикстурах и уже расходился
# (в session не попадал task_run_log — анализ 03.11.2026).
# НОВАЯ ТАБЛИЦА = добавить сюда (одно место).
_TRUNCATE = (
    "TRUNCATE task, task_tag, tag, chronicle, chronicle_payload, notification, "
    "task_run, task_run_log, task_relation, checklist, checklist_item, task_comment, "
    "task_assignee, task_artifact, task_branch, psi_document, psi_run, psi_run_item, "
    "eve_intent, assignment, dead_mnemonic, task_search_token, "
    "task_check, task_claim, task_question, unknown, task_attachment, "
    "task_attachment_version RESTART IDENTITY CASCADE"
)


@pytest.fixture
async def session(_test_db):
    """Сессия на тест; между тестами — TRUNCATE операционных таблиц (справочники живут)."""
    maker = async_sessionmaker(_test_db, expire_on_commit=False)
    # чистка и ДО теста: daemon-тесты убирают за собой не всегда — тест
    # должен быть герметичен от любого предшественника (04.11.2026)
    async with maker() as s:
        await s.execute(sa.text(_TRUNCATE))
        await s.execute(sa.text("UPDATE project SET next_number = 1"))
        await s.commit()
    async with maker() as s:
        yield s
    await s.execute(sa.text(_TRUNCATE))
    await s.execute(sa.text("UPDATE project SET next_number = 1"))
    await s.commit()


@pytest.fixture
async def client(_test_db):
    """HTTP-клиент поверх приложения на тестовой БД.
    Чистка до и после теста — герметичность от daemon-тестов и порядка
    запуска (04.11.2026)."""
    from httpx import ASGITransport, AsyncClient
    from main import app

    transport = ASGITransport(app=app)
    pre = async_sessionmaker(_test_db, expire_on_commit=False)
    async with pre() as s:
        await s.execute(sa.text(_TRUNCATE))
        await s.execute(sa.text("UPDATE project SET next_number = 1"))
        await s.commit()
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c
    async with pre() as s:
        await s.execute(sa.text(_TRUNCATE))
        await s.execute(sa.text("UPDATE project SET next_number = 1"))
        await s.commit()


@pytest.fixture
async def actor_id(_test_db):
    """id первого человека (Алексей) — актор по умолчанию этапа 1."""
    maker = async_sessionmaker(_test_db, expire_on_commit=False)
    async with maker() as s:
        from repository.models import User

        return (await s.execute(sa.select(User.id).where(User.name == "Алексей"))).scalar_one()
