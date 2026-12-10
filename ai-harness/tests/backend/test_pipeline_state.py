"""AC-4.1.2.1…AC-4.1.2.4: единый расчёт состояния конвейера проекта (СТ FNR_17 §4.1.2).

Чистая функция domain.pipeline_state — без БД: блокировка паузой/архивом/путём
и порядок причин «пауза, архив, путь» (AC-…1–3, по случаю на значение).
AC-…4 — по живой тестовой БД: расчёт по всем проектам выполняется РОВНО одним
SELECT (счётчик sa.event на движке) и не трогает ФС (подмена os.path/Path-проверок,
роняющая любое обращение). Глобальная пауза daemon.paused в расчёт не входит.
"""

from __future__ import annotations

import os
import pathlib

import pytest
import sqlalchemy as sa

# Импорты на уровне модуля ДО подмены диска: сам import ходит в ФС (os.stat)
from domain.pipeline_state import project_conveyor_state
from repository.project_queries import project_conveyor_states
from sqlalchemy import text as sa_text

# --- AC-4.1.2.1: пауза → заблокирован, причина «пауза» первая ---


def test_ac_4_1_2_1_pause_blocks_and_pause_reason_first():
    st = project_conveyor_state(paused=True, is_archived=False, path_status="ok")
    assert st.blocked is True
    assert st.reasons == ("paused",)
    assert st.paused is True
    # с несколькими причинами «пауза» всё равно первая (фиксированный порядок)
    st = project_conveyor_state(paused=True, is_archived=True, path_status="readonly")
    assert st.reasons[0] == "paused"


# --- блок-правило: архив тоже блокирует; полный порядок «пауза, архив, путь» ---


def test_archived_project_blocks_with_reason():
    st = project_conveyor_state(paused=False, is_archived=True, path_status="ok")
    assert st.blocked is True
    assert st.reasons == ("archived",)
    assert st.archived is True


def test_reason_order_is_pause_archive_path():
    st = project_conveyor_state(paused=True, is_archived=True, path_status="missing")
    assert st.blocked is True
    assert st.reasons == ("paused", "archived", "path")


# --- AC-4.1.2.2: путь missing/readonly → блок; ok/unknown → нет (по случаю) ---


@pytest.mark.parametrize(
    ("path_status", "expect_block"),
    [("missing", True), ("readonly", True), ("ok", False), ("unknown", False)],
)
def test_ac_4_1_2_2_path_status_blocks_by_value(path_status, expect_block):
    st = project_conveyor_state(paused=False, is_archived=False, path_status=path_status)
    assert st.blocked is expect_block
    assert st.path_blocked is expect_block
    assert st.reasons == (("path",) if expect_block else ())
    assert st.path_status == path_status


# --- AC-4.1.2.3: пауза + недоступный путь → две причины в порядке «пауза, путь» ---


def test_ac_4_1_2_3_pause_and_bad_path_two_reasons_in_order():
    for bad in ("missing", "readonly"):
        st = project_conveyor_state(paused=True, is_archived=False, path_status=bad)
        assert st.blocked is True
        assert st.reasons == ("paused", "path")


def test_clean_project_is_not_blocked():
    for status in ("ok", "unknown"):
        st = project_conveyor_state(paused=False, is_archived=False, path_status=status)
        assert st.blocked is False
        assert st.reasons == ()


# --- AC-4.1.2.4: все проекты = ровно один SELECT, обращений к ФС нет ---


async def test_ac_4_1_2_4_all_projects_one_query_and_no_fs(_test_db, session):
    """Счётчик sa.event на движке + подмена дисковых проверок: любое обращение роняет тест."""
    # расклад состояний: AH — пауза (путь ok); ZP — архив + missing; ZC — чистый unknown
    await session.execute(
        sa_text(
            "UPDATE project SET paused = true, paused_at = now(), path_status = 'ok' "
            "WHERE mnemonic = 'AH'"
        )
    )
    await session.execute(
        sa_text(
            "INSERT INTO project (id, name, mnemonic, path, is_archived, path_status) "
            "VALUES (gen_random_uuid(), 'Архивный', 'ZP', '/tmp/zp', true, 'missing')"
        )
    )
    await session.execute(
        sa_text(
            "INSERT INTO project (id, name, mnemonic, path, path_status) "
            "VALUES (gen_random_uuid(), 'Чистый', 'ZC', '/tmp/zc', 'unknown')"
        )
    )
    await session.commit()

    fs_calls: list[str] = []

    def _deny(name):
        def fail(*_args, **_kwargs):
            fs_calls.append(name)
            raise AssertionError(f"расчёт состояния обратился к ФС: {name}")

        return fail

    targets = [
        (os.path, "isdir", "os.path.isdir"),
        (os.path, "exists", "os.path.exists"),
        (os, "access", "os.access"),
        (os, "stat", "os.stat"),
        (pathlib.Path, "is_dir", "Path.is_dir"),
        (pathlib.Path, "exists", "Path.exists"),
        (pathlib.Path, "stat", "Path.stat"),
    ]
    originals = [(owner, name, getattr(owner, name)) for owner, name, _label in targets]
    queries: list[str] = []

    def _count(_conn, _cursor, statement, _parameters, _context, _executemany) -> None:
        queries.append(statement)

    # Подмена действует ТОЛЬКО на время расчёта и снимается до ассертов:
    # при падении теста форматирование отчёта pytest само ходит в ФС
    # (linecache → os.stat, _pytest → Path.exists) — активная заглушка роняла
    # сессию вместо отчёта об ошибке (найдено прогоном 10.12.2026).
    # Счётчик вешается на sync_engine: AsyncEngine событий не принимает.
    try:
        for owner, name, label in targets:
            setattr(owner, name, _deny(label))
        sa.event.listen(_test_db.sync_engine, "before_cursor_execute", _count)
        try:
            snapshot = await project_conveyor_states(session)
        finally:
            sa.event.remove(_test_db.sync_engine, "before_cursor_execute", _count)
    finally:
        for owner, name, func in originals:  # owner+name+оригинал — без zip-распаковки
            setattr(owner, name, func)

    assert fs_calls == [], "обращений к ФС быть не должно"
    assert len(queries) == 1, f"расчёт по всем проектам = один SELECT, выполнено {len(queries)}"

    try:
        # снапшот покрывает ВСЕ проекты — фильтра архива нет (архивные нужны 4.2.2)
        ids = {
            mnemonic: pid
            for mnemonic, pid in (
                await session.execute(sa_text("SELECT mnemonic, id FROM project"))
            ).all()
        }
        assert set(snapshot) == set(ids.values()), "снапшот должен покрывать все проекты"

        assert snapshot[ids["AH"]].state.blocked is True
        assert snapshot[ids["AH"]].state.reasons == ("paused",)
        assert snapshot[ids["AH"]].state.archived is False

        assert snapshot[ids["ZP"]].state.blocked is True
        assert snapshot[ids["ZP"]].state.reasons == ("archived", "path")
        assert snapshot[ids["ZP"]].state.path_blocked is True

        assert snapshot[ids["ZC"]].state.blocked is False
        assert snapshot[ids["ZC"]].state.reasons == ()
    finally:
        # уборка: project не входит в TRUNCATE фикстуры — снимаем состояние AH
        # и удаляем служебные проекты, чтобы не оставить след соседним тестам
        await session.execute(
            sa_text(
                "UPDATE project SET paused = false, paused_at = NULL, pause_reason = NULL, "
                "path_status = 'unknown', path_detail = NULL WHERE mnemonic = 'AH'"
            )
        )
        await session.execute(sa_text("DELETE FROM project WHERE mnemonic IN ('ZP', 'ZC')"))
        await session.commit()
