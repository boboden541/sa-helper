"""AC-4.1.1.1: миграции применяются на чистой БД, откатываются, повтор идемпотентен."""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy import text as sa_text
from sqlalchemy.exc import IntegrityError

ROOT = Path(__file__).resolve().parents[2]
# уникальное имя базы на прогон: фиксированное ai_harness_mig_test сталкивало
# параллельные прогоны набора (пуш-хук + вторая сессия) на DROP/CREATE —
# b0d1eef закрыл коллизию только главной тестовой БД (анализ 06.11.2026)
MIG_DB = f"ai_harness_mig_test_{os.getpid()}_{int(time.time())}"

# хост из окружения (по образцу tests/conftest.py:22-30): захардкоженный localhost
# ронял прогон из контейнера агента — postgres доступен только по host.docker.internal
TEST_URL = os.environ.get(
    "TEST_DATABASE_URL", "postgresql+asyncpg://harness:harness@localhost:5433/ai_harness_test"
)
# admin-DSN для drop/create MIG_DB — без +asyncpg, административная база ai_harness
ADMIN_URL = TEST_URL.replace("+asyncpg", "").rsplit("/", 1)[0] + "/ai_harness"
# URL subprocess'а alembic (env.py читает TEST_DATABASE_URL) — своя база MIG_DB
MIG_URL = TEST_URL.rsplit("/", 1)[0] + f"/{MIG_DB}"


async def _pg_exec(sql: str) -> None:
    import asyncpg

    conn = await asyncpg.connect(ADMIN_URL)
    try:
        await conn.execute(sql)
    finally:
        await conn.close()


# AC-4.1.1.4: какие столбцы 0025 обязаны появляться/исчезать, и как ограничения
# называются в БД (конвенция добавляет префикс таблицы: ck_task_artifact_kind
# живёт в базе как ck_task_artifact_ck_task_artifact_kind — анализ AH-280 §2)
STATE_COLUMNS = [
    ("project", "paused"),
    ("project", "paused_at"),
    ("project", "paused_by"),
    ("project", "pause_reason"),
    ("project", "path_status"),
    ("project", "path_checked_at"),
    ("project", "path_detail"),
    ("task_run", "stop_requested_at"),
    ("task_run", "stopped_at"),
]


# AC-4.7.1.5 (AH-298): шесть ключей вокруг задачи — каскадное удаление (0026).
# Понижение обязано вернуть прежнее поведение: блокировку родителя (NO ACTION).
CASCADE_FKS = [
    "fk_task_project_id_project",
    "fk_checklist_task_id_task",
    "fk_task_branch_task_id_task",
    "fk_psi_document_story_id_task",
    "fk_psi_run_psi_doc_id_psi_document",
]
SET_NULL_FKS = ["fk_checklist_item_bug_task_id_task"]


async def _fk_deletion_actions() -> dict[str, str]:
    """Действия ON DELETE шести ключей в каталоге базы MIG_DB (confdeltype)."""
    import asyncpg

    conn = await asyncpg.connect(MIG_URL.replace("+asyncpg", ""))
    try:
        rows = await conn.fetch(
            "SELECT conname, confdeltype FROM pg_constraint WHERE conname = ANY($1::text[])",
            [*CASCADE_FKS, *SET_NULL_FKS],
        )
        return {
            r["conname"]: r["confdeltype"].decode()
            if isinstance(r["confdeltype"], bytes)
            else r["confdeltype"]
            for r in rows
        }
    finally:
        await conn.close()


async def _pg_column_default(table: str, column: str) -> str | None:
    """Дефолт столбца в каталоге базы MIG_DB (column_default), None — столбца нет."""
    import asyncpg

    conn = await asyncpg.connect(MIG_URL.replace("+asyncpg", ""))
    try:
        return await conn.fetchval(
            "SELECT column_default FROM information_schema.columns "
            "WHERE table_schema='public' AND table_name=$1 AND column_name=$2",
            table,
            column,
        )
    finally:
        await conn.close()


async def _conveyor_state():
    """Срез схемы MIG_DB: версия, столбцы 0025, тексты CHECK (types.SimpleNamespace)."""
    from types import SimpleNamespace

    import asyncpg

    conn = await asyncpg.connect(MIG_URL.replace("+asyncpg", ""))
    try:
        version = await conn.fetchval("SELECT version_num FROM alembic_version")
        present, missing = [], []
        for table, column in STATE_COLUMNS:
            found = await conn.fetchval(
                "SELECT 1 FROM information_schema.columns "
                "WHERE table_schema='public' AND table_name=$1 AND column_name=$2",
                table,
                column,
            )
            (present if found else missing).append(f"{table}.{column}")

        async def cdef(short: str, table: str):
            name = f"ck_{table}_{short}"
            return await conn.fetchval(
                "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
                "WHERE conrelid = ($1 || '.' || $2)::regclass AND conname = $3",
                "public",
                table,
                name,
            )

        kind_def = await cdef("ck_task_artifact_kind", "task_artifact")
        return SimpleNamespace(
            version=version,
            present_columns=present,
            missing_columns=missing,
            pause_state_def=await cdef("ck_project_pause_state", "project"),
            stop_state_def=await cdef("ck_task_run_stop_state", "task_run"),
            handoff_len_def=await cdef("ck_task_artifact_handoff_len", "task_artifact"),
            kind_def=kind_def,
        )
    finally:
        await conn.close()


@pytest.mark.skipif(
    importlib.util.find_spec("alembic") is None, reason="alembic недоступен интерпретатору"
)
async def test_upgrade_downgrade_reupgrade():
    await _pg_exec(f'DROP DATABASE IF EXISTS "{MIG_DB}"')
    await _pg_exec(f'CREATE DATABASE "{MIG_DB}"')
    env = {**os.environ, "TEST_DATABASE_URL": MIG_URL}

    def run(*args):
        # python -m alembic вместо venv-скрипта: .venv/bin/alembic — артефакт
        # host-машины (шебанг на интерпретатор macOS), в контейнере зонд давал
        # FileNotFoundError; модуль живёт рядом с интерпретатором прогона
        return subprocess.run(
            [sys.executable, "-m", "alembic", *args],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
        )

    up1 = run("upgrade", "head")
    assert up1.returncode == 0, up1.stderr
    # AC-4.1.1.4: после подъёма столбцы состояния и новые ограничения на месте
    state = await _conveyor_state()
    # голова цепочки — 0040 (решение по остановке); 0039 — изыскание; 0038 — FNR-22 волны 2–6:
    # вложения, артефакты проверок, охват файлов; 0037 — статус not_done и причина пункта
    assert state.version == "0040", state.version
    assert await _pg_column_default("task_run", "last_context_tokens") is not None
    assert await _pg_column_default("connection", "context_window_tokens") is not None
    assert state.missing_columns == [], state.missing_columns
    assert state.pause_state_def, "ck_project_pause_state не поднят"
    assert state.stop_state_def, "ck_task_run_stop_state не поднят"
    assert state.handoff_len_def, "ck_task_artifact_handoff_len не поднят"
    assert "handoff" in state.kind_def, state.kind_def
    # AC-4.3.1 (AH-286): столбец 0027 на месте — NOT NULL с дефолтом false
    deleting_def = await _pg_column_default("task_run", "project_deleting")
    assert deleting_def is not None, "task_run.project_deleting не поднят"
    assert "false" in deleting_def.lower(), deleting_def
    # AC-4.7.1.5: после подъёма пять ключей каскадируют, ссылка на баг очищается
    actions = await _fk_deletion_actions()
    assert len(actions) == len(CASCADE_FKS) + len(SET_NULL_FKS), actions
    assert all(actions[name] == "c" for name in CASCADE_FKS), actions
    assert all(actions[name] == "n" for name in SET_NULL_FKS), actions
    up2 = run("upgrade", "head")
    assert up2.returncode == 0 and "Running upgrade" not in up2.stdout, up2.stdout
    down = run("downgrade", "0025")
    assert down.returncode == 0, down.stderr
    # AC-4.7.1.5: понижение на шаг возвращает всем шести ключам прежнее поведение
    # (блокировка родителя), столбцы 0025 при этом остаются на месте;
    # AH-286: понижение прошло через 0026 и 0027 — столбец project_deleting снят
    state = await _conveyor_state()
    assert state.version == "0025", state.version
    assert state.missing_columns == [], state.missing_columns
    assert await _pg_column_default("task_run", "project_deleting") is None, (
        "task_run.project_deleting не снят понижением"
    )
    actions = await _fk_deletion_actions()
    assert all(action == "a" for action in actions.values()), actions
    down = run("downgrade", "0024")
    assert down.returncode == 0, down.stderr
    # AC-4.1.1.4: понижение на шаг до головы снимает столбцы и ограничения 0025
    state = await _conveyor_state()
    assert state.version == "0024", state.version
    assert state.present_columns == [], state.present_columns
    assert len(state.missing_columns) == len(STATE_COLUMNS), state.missing_columns
    assert state.pause_state_def is None, state.pause_state_def
    assert state.stop_state_def is None, state.stop_state_def
    assert state.handoff_len_def is None, state.handoff_len_def
    assert state.kind_def is not None and "handoff" not in state.kind_def, state.kind_def
    # повторное поднятие — без ошибки, состояние и каскады восстановлены
    up3 = run("upgrade", "head")
    assert up3.returncode == 0, up3.stderr
    state = await _conveyor_state()
    assert state.version == "0040" and state.missing_columns == []
    actions = await _fk_deletion_actions()
    assert all(actions[name] == "c" for name in CASCADE_FKS), actions
    assert all(actions[name] == "n" for name in SET_NULL_FKS), actions
    down = run("downgrade", "base")
    assert down.returncode == 0, down.stderr
    up3 = run("upgrade", "head")
    assert up3.returncode == 0, up3.stderr

    await _pg_exec(f'DROP DATABASE IF EXISTS "{MIG_DB}"')


# AH-383 AC-5: GIN trgm-индексы тел поиска — имена из 0034_search_body_trgm.py
SEARCH_BODY_INDEXES = ("idx_task_artifact_body_trgm", "idx_task_comment_body_trgm")


async def _body_indexes_present() -> set[str]:
    """Имена двух индексов 0034, найденные в pg_indexes базы MIG_DB."""
    import asyncpg

    conn = await asyncpg.connect(MIG_URL.replace("+asyncpg", ""))
    try:
        rows = await conn.fetch(
            "SELECT indexname FROM pg_indexes "
            "WHERE schemaname='public' AND indexname = ANY($1::text[])",
            list(SEARCH_BODY_INDEXES),
        )
        return {r["indexname"] for r in rows}
    finally:
        await conn.close()


async def _search_token_state() -> dict:
    """Объекты 0035 в базе MIG_DB: таблица, GIN на токенах, оба триггера."""
    import asyncpg

    conn = await asyncpg.connect(MIG_URL.replace("+asyncpg", ""))
    try:
        return {
            "table": await conn.fetchval(
                "SELECT 1 FROM information_schema.tables "
                "WHERE table_schema='public' AND table_name='task_search_token'"
            )
            == 1,
            "gin": await conn.fetchval(
                "SELECT 1 FROM pg_indexes WHERE schemaname='public' "
                "AND indexname='idx_task_search_token_trgm'"
            )
            == 1,
            "triggers": await conn.fetchval(
                "SELECT count(*) FROM pg_trigger WHERE tgname IN ("
                "'trg_artifact_search_tokens', 'trg_comment_search_tokens')"
            )
            == 2,
            "token_fn": await conn.fetchval(
                "SELECT 1 FROM pg_proc WHERE proname='fn_search_tokens'"
            )
            == 1,
        }
    finally:
        await conn.close()


@pytest.mark.skipif(
    importlib.util.find_spec("alembic") is None, reason="alembic недоступен интерпретатору"
)
async def test_migrations_search_indexes():
    """AH-383 AC-5: upgrade→down→up на отдельной БД; pg_indexes: после up оба
    индекса есть, после down нет. Down 0034 НЕ трогает расширение pg_trgm —
    его down живёт в 0002_ext_trgm.py. 0035 (токен-таблица AC-3): после up
    таблица/GIN/триггеры на месте, downgrade снимает ТОЛЬКО их — индексы 0034
    и pg_trgm остаются."""
    import asyncpg

    await _pg_exec(f'DROP DATABASE IF EXISTS "{MIG_DB}"')
    await _pg_exec(f'CREATE DATABASE "{MIG_DB}"')
    env = {**os.environ, "TEST_DATABASE_URL": MIG_URL}

    def run(*args):
        # python -m alembic — см. комментарий в test_upgrade_downgrade_reupgrade
        return subprocess.run(
            [sys.executable, "-m", "alembic", *args],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
        )

    up = run("upgrade", "head")
    assert up.returncode == 0, up.stderr
    assert await _body_indexes_present() == set(SEARCH_BODY_INDEXES)
    token_state = await _search_token_state()
    assert token_state == {"table": True, "gin": True, "triggers": True, "token_fn": True}, (
        token_state
    )

    down = run("downgrade", "0034")
    assert down.returncode == 0, down.stderr
    # 0035 down снимает только свои объекты…
    token_state = await _search_token_state()
    assert token_state == {"table": False, "gin": False, "triggers": False, "token_fn": False}, (
        token_state
    )
    # …а индексы 0034 и расширение pg_trgm не трогает
    assert await _body_indexes_present() == set(SEARCH_BODY_INDEXES)

    conn = await asyncpg.connect(MIG_URL.replace("+asyncpg", ""))
    try:
        assert await conn.fetchval("SELECT 1 FROM pg_extension WHERE extname='pg_trgm'") == 1, (
            "down 0034 не должен снимать расширение pg_trgm (его down — в 0002)"
        )
    finally:
        await conn.close()

    up = run("upgrade", "head")
    assert up.returncode == 0, up.stderr
    assert await _body_indexes_present() == set(SEARCH_BODY_INDEXES)
    token_state = await _search_token_state()
    assert token_state == {"table": True, "gin": True, "triggers": True, "token_fn": True}, (
        token_state
    )

    await _pg_exec(f'DROP DATABASE IF EXISTS "{MIG_DB}"')


async def test_mnemonic_of_deleted_project_not_reusable(session):
    """AC-4.1.1.3: мнемоника удалённого проекта отклоняется (dead_mnemonic)."""
    from repository.models import DeadMnemonic, Project

    # проект-справочник не_TRUNCATE'ится фикстурой — прибираем за собой
    await session.execute(sa.text("DELETE FROM project WHERE mnemonic = 'ZZ'"))
    await session.execute(
        sa.text(
            "INSERT INTO project (id, name, mnemonic, path) "
            "VALUES (gen_random_uuid(), 'Тестовый', 'ZZ', '/tmp') "
            "ON CONFLICT DO NOTHING"
        )
    )
    await session.execute(sa.insert(DeadMnemonic).values(mnemonic="ZZ"))
    await session.commit()
    with pytest.raises(IntegrityError):
        dup = Project(name="Дубль", mnemonic="ZZ", path="/tmp")
        session.add(dup)
        await session.flush()
    await session.rollback()
    await session.execute(sa.text("DELETE FROM project WHERE mnemonic = 'ZZ'"))
    await session.commit()


async def test_check_constraints_reject_bad_values(session):
    """AC-4.1.1.4: недопустимые priority отклоняются ограничением."""
    from repository.models import Task

    project_id = (
        await session.execute(sa_text("SELECT id FROM project WHERE mnemonic='AH'"))
    ).scalar_one()
    type_id = (
        await session.execute(sa_text("SELECT id FROM task_type WHERE key='common_task'"))
    ).scalar_one()
    fv_id = (
        await session.execute(
            sa_text("SELECT id FROM flow_version WHERE is_current AND is_published LIMIT 1")
        )
    ).scalar_one()
    author = (
        await session.execute(sa_text("SELECT id FROM \"user\" WHERE name='Алексей'"))
    ).scalar_one()

    bad = Task(
        project_id=project_id,
        code="AH-999",
        task_type_id=type_id,
        title="Плохой приоритет",
        description_md="",
        status_key="todo",
        flow_version_id=fv_id,
        priority="urgent",
        author_id=author,
    )
    session.add(bad)
    with pytest.raises(IntegrityError):
        await session.flush()
    await session.rollback()
