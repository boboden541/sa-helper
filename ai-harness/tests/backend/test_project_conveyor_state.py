"""AC-4.1.1.1…AC-4.1.1.3: состояние конвейера проекта и стоп-отметки (0025, СТ FNR_17 §4.1.1).

Столбцы паузы/пути у project, отметки остановки у task_run, вид handoff у
task_artifact — проверяются по живой схеме тестовой БД (фикстура поднимает
миграции до head) и по отклонению недопустимых комбинаций базой.
"""

from __future__ import annotations

import pytest
from sqlalchemy import text as sa_text
from sqlalchemy.exc import IntegrityError

# Ожидаемая схема после 0025: (тип information_schema, умолчание, nullable)
# — умолчания сверяются дословно с тем, что пишет PostgreSQL в column_default.
EXPECTED_COLUMNS: dict[str, dict[str, tuple[str, str | None, str]]] = {
    "project": {
        "paused": ("boolean", "false", "NO"),
        "paused_at": ("timestamp with time zone", None, "YES"),
        "paused_by": ("uuid", None, "YES"),
        "pause_reason": ("text", None, "YES"),
        "path_status": ("character varying", "'unknown'::character varying", "NO"),
        "path_checked_at": ("timestamp with time zone", None, "YES"),
        "path_detail": ("text", None, "YES"),
    },
    "task_run": {
        "stop_requested_at": ("timestamp with time zone", None, "YES"),
        "stopped_at": ("timestamp with time zone", None, "YES"),
    },
}

HANDOFF_LIMIT = 20000


async def _columns(session, table: str) -> dict[str, tuple[str, str | None, str]]:
    rows = await session.execute(
        sa_text(
            "SELECT column_name, data_type, column_default, is_nullable "
            "FROM information_schema.columns "
            "WHERE table_schema='public' AND table_name = :t"
        ),
        {"t": table},
    )
    return {r[0]: (r[1], r[2], r[3]) for r in rows}


async def _constraint_def(session, table: str, name: str) -> str | None:
    """Текст ограничения по имени в БД (CHECK конвенция зовёт ck_<таблица>_<имя>)."""
    return (
        await session.execute(
            sa_text(
                "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
                "WHERE conrelid = to_regclass(:tbl) AND conname = :name"
            ),
            {"tbl": f"public.{table}", "name": name},
        )
    ).scalar_one_or_none()


async def _make_task(session):
    """Задача-мишень для прогонов и артефактов (образец — test_migrations.py)."""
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
    task = Task(
        project_id=project_id,
        code="AH-990",
        task_type_id=type_id,
        title="Миграция 0025",
        description_md="",
        status_key="todo",
        flow_version_id=fv_id,
        priority="medium",
        author_id=author,
    )
    session.add(task)
    await session.flush()
    return task


# --- AC-4.1.1.1: столбцы существуют с типами/умолчаниями, версия схемы — 0025 ---


async def test_project_conveyor_state_columns(session):
    for table, expected in EXPECTED_COLUMNS.items():
        actual = await _columns(session, table)
        for column, spec in expected.items():
            assert column in actual, f"{table}.{column} отсутствует после 0025"
            assert actual[column] == spec, f"{table}.{column}: {actual[column]} != ожидаемых {spec}"
    # task_artifact.kind остаётся varchar(16) (четыре вида укладываются)
    arts = await _columns(session, "task_artifact")
    assert "kind" in arts and arts["kind"][0] == "character varying"
    # версия схемы — голова цепочки миграций (0027 добавляет AH-286, столбцы 0025/0026 остаются)
    version = (
        await session.execute(sa_text("SELECT version_num FROM alembic_version"))
    ).scalar_one()
    # голова цепочки — 0028 (FNR_18: реестр ресурсов qa_resource; 0027 AH-286 ниже)
    assert version == "0028"  # FNR_18: голова цепочки — реестр ресурсов проб
    # автор паузы ссылается на user с очисткой при удалении (СТ §4.1.1.2.5)
    fk_def = await _constraint_def(session, "project", "fk_project_paused_by_user")
    assert fk_def is not None, "fk_project_paused_by_user отсутствует"
    assert "SET NULL" in fk_def
    # лимит вида handoff — 20 000 знаков, действует только для handoff
    len_def = await _constraint_def(
        session, "task_artifact", "ck_task_artifact_ck_task_artifact_handoff_len"
    )
    assert len_def is not None and "20000" in len_def


# --- AC-4.1.1.2: существующие строки получают умолчания (пауза «нет», путь «не проверен») ---


async def test_existing_rows_get_defaults(session):
    from repository.models import TaskRun

    # сид-проект переживёт TRUNCATE фикстуры — существующая строка
    row = (
        await session.execute(
            sa_text(
                "SELECT paused, paused_at, paused_by, pause_reason, "
                "path_status, path_checked_at, path_detail "
                "FROM project WHERE mnemonic='AH'"
            )
        )
    ).one()
    assert row.paused is False and row.paused_at is None and row.paused_by is None
    assert row.pause_reason is None and row.path_status == "unknown"
    assert row.path_checked_at is None and row.path_detail is None

    # новая строка без указания новых столбцов получает те же умолчания
    await session.execute(
        sa_text(
            "INSERT INTO project (id, name, mnemonic, path) "
            "VALUES (gen_random_uuid(), 'Свежий', 'ZZ', '/tmp')"
        )
    )
    fresh = (
        await session.execute(
            sa_text("SELECT paused, path_status FROM project WHERE mnemonic='ZZ'")
        )
    ).one()
    assert fresh.paused is False and fresh.path_status == "unknown"

    # у прогона обе отметки остановки NULL (task_run очищается фикстурой — вставляем сами)
    task = await _make_task(session)
    agent_id = (
        await session.execute(sa_text("SELECT id FROM \"user\" WHERE name='Алексей'"))
    ).scalar_one()
    run = TaskRun(task_id=task.id, agent_id=agent_id, status_key="in_progress")
    session.add(run)
    await session.flush()
    marks = (
        await session.execute(
            sa_text("SELECT stop_requested_at, stopped_at FROM task_run WHERE id=:i"),
            {"i": run.id},
        )
    ).one()
    assert marks.stop_requested_at is None and marks.stopped_at is None
    await session.execute(sa_text("DELETE FROM project WHERE mnemonic='ZZ'"))
    await session.commit()


# --- AC-4.1.1.3: база отклоняет 6 недопустимых комбинаций (по инструкции на случай) ---


async def test_reject_pause_flag_without_time(session):
    with pytest.raises(IntegrityError):
        await session.execute(sa_text("UPDATE project SET paused = true WHERE mnemonic='AH'"))
    await session.rollback()


async def test_reject_pause_time_without_flag(session):
    with pytest.raises(IntegrityError):
        await session.execute(
            sa_text("UPDATE project SET paused = false, paused_at = now() WHERE mnemonic='AH'")
        )
    await session.rollback()


async def test_reject_bad_path_status(session):
    with pytest.raises(IntegrityError):
        await session.execute(
            sa_text("UPDATE project SET path_status = 'broken' WHERE mnemonic='AH'")
        )
    await session.rollback()


async def test_reject_stopped_at_without_request(session):
    from repository.models import TaskRun

    task = await _make_task(session)
    agent_id = (
        await session.execute(sa_text("SELECT id FROM \"user\" WHERE name='Алексей'"))
    ).scalar_one()
    run = TaskRun(task_id=task.id, agent_id=agent_id, status_key="in_progress")
    session.add(run)
    await session.flush()
    with pytest.raises(IntegrityError):
        await session.execute(
            sa_text("UPDATE task_run SET stopped_at = now() WHERE id = :i"), {"i": run.id}
        )
    await session.rollback()


async def test_reject_bad_artifact_kind(session):
    from repository.models import TaskArtifact

    task = await _make_task(session)
    author = (
        await session.execute(sa_text("SELECT id FROM \"user\" WHERE name='Алексей'"))
    ).scalar_one()
    artifact = TaskArtifact(
        task_id=task.id, kind="handoff_note", version=1, body_md="x", created_by=author
    )
    session.add(artifact)
    with pytest.raises(IntegrityError):
        await session.flush()
    await session.rollback()


async def test_reject_handoff_over_20000(session):
    from repository.models import TaskArtifact

    task = await _make_task(session)
    author = (
        await session.execute(sa_text("SELECT id FROM \"user\" WHERE name='Алексей'"))
    ).scalar_one()
    # контроль: ровно 20000 знаков проходит (лимит — включительно)
    ok = TaskArtifact(
        task_id=task.id, kind="handoff", version=1, body_md="и" * HANDOFF_LIMIT, created_by=author
    )
    session.add(ok)
    await session.flush()
    # контроль: dev_report длиннее лимита не отклоняется — лимит только у handoff
    long_report = TaskArtifact(
        task_id=task.id,
        kind="dev_report",
        version=1,
        body_md="о" * (HANDOFF_LIMIT + 1),
        created_by=author,
    )
    session.add(long_report)
    await session.flush()
    # сам случай: handoff длиннее 20000 знаков отклоняется
    over = TaskArtifact(
        task_id=task.id,
        kind="handoff",
        version=2,
        body_md="х" * (HANDOFF_LIMIT + 1),
        created_by=author,
    )
    session.add(over)
    with pytest.raises(IntegrityError):
        await session.flush()
    await session.rollback()
