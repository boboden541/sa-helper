"""AC-4.5.2.1…AC-4.5.2.10: состояние конвейера в API без ходьбы по диску (СТ FNR_17 §4.5.2).

status() читает ТОЛЬКО базу: предупреждения пути — из project.path_status (пишет
демон 4.2.1), живость демона — по пульсу daemon:heartbeat (порог 150 с — как
healthcheck контейнера), счётчики прогонов — по task_run (чат-боты не считаются).
НФТ §4.5.2.6: ≤6 запросов на 20 проектах; вызов status() ≤200 мс после прогрева
при 5 проектах и 100 незавершённых прогонах. GET /projects дополняется полями
паузы и пути; смена пути сбрасывает состояние пути; GET /pipeline-paused —
прежний ответ {paused} (AC-4.5.2.8).

app_setting не входит в TRUNCATE фикстуры — ключи daemon.*, созданные тестами,
удаляются в finally (образец test_pause_scenarios). Подмена диска снимается ДО
ассертов: отчёт pytest сам ходит в ФС (образец test_pipeline_state.py).
"""

from __future__ import annotations

import datetime as dt
import os
import pathlib
import time
from contextlib import contextmanager

import pytest
import sqlalchemy as sa
from sqlalchemy import text as sa_text

_NOW = dt.datetime(2026, 12, 11, 12, 0, 0, tzinfo=dt.timezone.utc)


# --- помощники: пульс в формате scheduler, подмена диска, счётчик запросов -----


def _pulse(seconds_ago: float) -> str:
    """Наивная UTC ISO-строка — формат демона (to_char 'YYYY-MM-DD\"T\"HH24:MI:SS.US')."""
    moment = _NOW - dt.timedelta(seconds=seconds_ago)
    return moment.strftime("%Y-%m-%dT%H:%M:%S.%f")


_FS_TARGETS = (
    (os.path, "isdir", "os.path.isdir"),
    (os.path, "exists", "os.path.exists"),
    (os, "access", "os.access"),
    (os, "stat", "os.stat"),
    (pathlib.Path, "is_dir", "Path.is_dir"),
    (pathlib.Path, "exists", "Path.exists"),
    (pathlib.Path, "stat", "Path.stat"),
)


@contextmanager
def _fs_denied():
    """Любое обращение к ФС в охраняемой зоне фиксируется (и роняет расчёт)."""
    calls: list[str] = []

    def _deny(label):
        def fail(*_args, **_kwargs):
            calls.append(label)
            raise AssertionError(f"обращение к ФС: {label}")

        return fail

    originals = [(owner, name, getattr(owner, name)) for owner, name, _label in _FS_TARGETS]
    try:
        for owner, name, label in _FS_TARGETS:
            setattr(owner, name, _deny(label))
        yield calls
    finally:
        for owner, name, func in originals:  # owner+name+оригинал — без zip-распаковки
            setattr(owner, name, func)


@contextmanager
def _query_counter(_test_db):
    """Счётчик SQL-запросов на sync_engine (AsyncEngine событий не принимает)."""
    queries: list[str] = []

    def _count(_conn, _cursor, statement, _parameters, _context, _executemany) -> None:
        queries.append(statement)

    sa.event.listen(_test_db.sync_engine, "before_cursor_execute", _count)
    try:
        yield queries
    finally:
        sa.event.remove(_test_db.sync_engine, "before_cursor_execute", _count)


async def _sandbox_project(session, mnemonic: str, tmp_path):
    """Проект с реальной папкой (create_project → prepare_path, образец AH-282)."""
    from repository.models import Project
    from usecase.settings.projects import ProjectInput, create_project

    project = await create_project(
        session,
        ProjectInput(name=f"Проект {mnemonic}", mnemonic=mnemonic, path=str(tmp_path / mnemonic)),
    )
    await session.commit()
    return await session.get(Project, project.id)


async def _set_path_state(session, mnemonic: str, status_key: str, detail: str | None):
    await session.execute(
        sa_text(
            "UPDATE project SET path_status = :st, path_detail = :d, "
            "path_checked_at = '2026-12-08T10:16:31+00:00'::timestamptz WHERE mnemonic = :m"
        ),
        {"st": status_key, "d": detail, "m": mnemonic},
    )
    await session.commit()
    # сырой UPDATE обходит identity map: сбросить кэш ORM, чтобы последующий
    # session.get увидел состояние из базы (как свежая сессия API-запроса)
    session.expire_all()


async def _set_setting(session, key: str, value: str | None) -> None:
    await session.execute(sa_text("DELETE FROM app_setting WHERE key = :k"), {"k": key})
    if value is not None:
        await session.execute(
            sa_text("INSERT INTO app_setting (key, value) VALUES (:k, :v)"),
            {"k": key, "v": value},
        )
    await session.commit()


async def _actor(session):
    from repository.models import User

    return (await session.execute(sa.select(User).where(User.name == "Алексей"))).scalar_one()


async def _task(session, actor, mnemonic: str, title: str):
    from repository.models import Task
    from usecase.task.create_task import CreateTaskInput, create_task

    created = await create_task(
        session,
        actor,
        CreateTaskInput(
            project_mnemonic=mnemonic,
            type_key="common_task",
            title=title,
            priority="low",
            author_tag="by_human",
        ),
    )
    return (await session.execute(sa.select(Task).where(Task.code == created.code))).scalar_one()


async def _cleanup_projects(session, prefix: str) -> None:
    await session.execute(sa_text(f"DELETE FROM project WHERE mnemonic LIKE '{prefix}%'"))
    await session.commit()


# --- чистые функции домена: пульс и грейс (без БД, AC-4.5.2.3 / AC-4.5.2.9) ----


def test_daemon_alive_fresh_pulse_true():
    from domain.pipeline_state import daemon_alive

    assert daemon_alive(_pulse(0), now=_NOW) is True


def test_daemon_alive_threshold_150_and_stale_false():
    from domain.pipeline_state import daemon_alive

    assert daemon_alive(_pulse(150), now=_NOW) is True  # ровно порог — жив
    assert daemon_alive(_pulse(151), now=_NOW) is False  # старше 150 с — не отвечает


def test_daemon_alive_missing_pulse_false():
    from domain.pipeline_state import daemon_alive

    assert daemon_alive(None, now=_NOW) is False  # демон ни разу не запускался (§4.5.2.2 п.11)
    assert daemon_alive("", now=_NOW) is False


def test_daemon_alive_corrupted_pulse_false_without_error():
    from domain.pipeline_state import daemon_alive

    assert daemon_alive("не-время", now=_NOW) is False  # повреждён — без ошибки (§4.5.2.2 п.12)


def test_daemon_alive_naive_utc_and_aware_pulse():
    from domain.pipeline_state import daemon_alive

    assert daemon_alive(_pulse(10), now=_NOW) is True  # наивная трактуется как UTC
    assert daemon_alive((_NOW - dt.timedelta(seconds=10)).isoformat(), now=_NOW) is True
    assert daemon_alive((_NOW - dt.timedelta(seconds=200)).isoformat(), now=_NOW) is False


def test_stop_grace_seconds_zero_kept_garbage_default():
    from domain.pipeline_state import DEFAULT_STOP_GRACE_SECONDS, stop_grace_seconds

    assert DEFAULT_STOP_GRACE_SECONDS == 180
    assert stop_grace_seconds("0") == 0  # AC-4.5.2.9: 0 — сразу принудительная остановка
    assert stop_grace_seconds("300") == 300
    assert stop_grace_seconds(None) == 180  # ключа нет
    assert stop_grace_seconds("") == 180
    assert stop_grace_seconds("мусор") == 180
    assert stop_grace_seconds("-5") == 180  # отрицательное — как у демона (AH-286)
    assert stop_grace_seconds("5.5") == 5  # арифметика демона int(float(...))


# --- AC-4.5.2.1: missing/readonly → предупреждение пути из базы, ФС не трогается -


@pytest.mark.parametrize("bad_status", ["missing", "readonly"])
async def test_ac_4_5_2_1_path_warning_from_db_no_fs(session, tmp_path, _test_db, bad_status):
    from usecase.settings import pipeline as pipeline_uc

    await _sandbox_project(session, "PB1", tmp_path)
    await _set_path_state(session, "PB1", bad_status, "Каталог не существует: /tmp/pb1")
    try:
        with _fs_denied() as fs_calls:
            with _query_counter(_test_db) as queries:
                answer = await pipeline_uc.status(session)

        assert fs_calls == [], "обращений к ФС быть не должно (AC-4.5.2.1)"
        assert len(queries) <= 6, f"НФТ: ≤6 запросов, выполнено {len(queries)}"
        # предупреждение проекта ищется по мнемонике (досье §11 п.2): project не
        # входит в TRUNCATE — «хвост» чужого теста с плохим путём не должен ломать
        warn = [
            w
            for w in answer["warnings"]
            if w.get("kind") == "project_path_unavailable" and w.get("project") == "PB1"
        ]
        assert len(warn) == 1, "одно предупреждение на недоступный путь"
        w = warn[0]
        assert w["level"] == "danger"
        assert w["message"] == "Путь проекта PB1 недоступен"  # без слова «приостановлен»
        assert w["goto"] == "#settings/projects"
        assert w["project"] == "PB1"
        assert w["techDetail"] == "Каталог не существует: /tmp/pb1"
        proj = {p["mnemonic"]: p for p in answer["projects"]}
        assert proj["PB1"]["pathStatus"] == bad_status
        assert proj["PB1"]["pathDetail"] == "Каталог не существует: /tmp/pb1"
        assert proj["PB1"]["pathCheckedAt"] == "2026-12-08T10:16:31+00:00"
        assert proj["PB1"]["paused"] is False
        assert proj["PB1"]["stopping"] is False
    finally:
        await _cleanup_projects(session, "PB1")


async def test_ac_4_5_2_1_tech_detail_null_when_empty(session, tmp_path):
    """path_detail может быть NULL → techDetail: null (досье §8 п.6)."""
    from usecase.settings import pipeline as pipeline_uc

    await _sandbox_project(session, "PB4", tmp_path)
    await _set_path_state(session, "PB4", "missing", None)
    try:
        answer = await pipeline_uc.status(session)
        warn = [
            w
            for w in answer["warnings"]
            if w.get("kind") == "project_path_unavailable" and w.get("project") == "PB4"
        ]
        assert len(warn) == 1
        assert warn[0]["techDetail"] is None
    finally:
        await _cleanup_projects(session, "PB4")


# --- AC-4.5.2.2: нет активного подключения; оба типа одновременно --------------


async def test_ac_4_5_2_2_no_active_connection_and_both(session, tmp_path, _test_db):
    from usecase.settings import pipeline as pipeline_uc

    states = (await session.execute(sa_text("SELECT id, is_active FROM connection"))).all()
    await session.execute(sa_text("UPDATE connection SET is_active = false"))
    await session.commit()
    try:
        answer = await pipeline_uc.status(session)
        warns = {w["kind"]: w for w in answer["warnings"]}
        w = warns["no_active_connection"]
        assert w["level"] == "warn"
        assert w["message"] == "ИИ-провайдер не подключён: агенты конвейера не запустятся"
        assert w["goto"] == "#settings/providers"
        assert "project" not in w and "techDetail" not in w  # только у path-предупреждения

        # оба типа одновременно: + недоступный путь проекта (оба в ОДНОМ ответе)
        await _sandbox_project(session, "PB2", tmp_path)
        await _set_path_state(session, "PB2", "missing", "деталь-2")
        answer = await pipeline_uc.status(session)
        kinds = {w["kind"] for w in answer["warnings"]}
        assert "no_active_connection" in kinds
        assert any(
            w["kind"] == "project_path_unavailable" and w.get("project") == "PB2"
            for w in answer["warnings"]
        )
    finally:
        await _cleanup_projects(session, "PB2")
        for cid, active in states:  # восстановить прежнюю активность подключений
            await session.execute(
                sa_text("UPDATE connection SET is_active = :a WHERE id = :i"),
                {"a": active, "i": cid},
            )
        await session.commit()


# --- AC-4.5.2.3: daemonAlive по пульсу daemon:heartbeat ------------------------


async def test_ac_4_5_2_3_daemon_alive_by_heartbeat(session):
    from usecase.settings import pipeline as pipeline_uc

    now = dt.datetime.now(dt.timezone.utc)
    try:
        await _set_setting(
            session,
            "daemon:heartbeat",
            (now - dt.timedelta(seconds=10)).strftime("%Y-%m-%dT%H:%M:%S.%f"),
        )
        assert (await pipeline_uc.status(session))["daemonAlive"] is True

        await _set_setting(
            session,
            "daemon:heartbeat",
            (now - dt.timedelta(seconds=151)).strftime("%Y-%m-%dT%H:%M:%S.%f"),
        )
        assert (await pipeline_uc.status(session))["daemonAlive"] is False

        await _set_setting(session, "daemon:heartbeat", None)  # демон ни разу не запускался
        assert (await pipeline_uc.status(session))["daemonAlive"] is False

        await _set_setting(session, "daemon:heartbeat", "сломано")  # повреждён — без ошибки
        assert (await pipeline_uc.status(session))["daemonAlive"] is False
    finally:
        await _set_setting(session, "daemon:heartbeat", None)


# --- AC-4.5.2.4: activeRuns/stoppingRuns по базе; чат-боты не считаются --------


async def test_ac_4_5_2_4_active_stopping_runs_chat_bots_excluded(session, tmp_path):
    from repository.models import TaskRun, User
    from usecase.settings import pipeline as pipeline_uc

    actor = await _actor(session)
    eve = (await session.execute(sa.select(User).where(User.is_chat_bot.is_(True)))).scalar_one()
    await _sandbox_project(session, "PA1", tmp_path)
    await _sandbox_project(session, "PA2", tmp_path)
    now = dt.datetime.now(dt.timezone.utc)

    session.add(
        TaskRun(
            task_id=(await _task(session, actor, "PA1", "Активный t1")).id,
            agent_id=actor.id,
            status_key="in_progress",
        )
    )
    session.add(  # останавливающийся не-чат прогон
        TaskRun(
            task_id=(await _task(session, actor, "PA1", "Останавливается t2")).id,
            agent_id=actor.id,
            status_key="in_progress",
            stop_requested_at=now,
        )
    )
    session.add(  # чат-бот: незавершённый с запросом остановки — в счёт не идёт
        TaskRun(
            task_id=(await _task(session, actor, "PA1", "Чат-бот t3")).id,
            agent_id=eve.id,
            status_key="in_progress",
            stop_requested_at=now,
        )
    )
    session.add(  # завершённый не-чат прогон — не активный
        TaskRun(
            task_id=(await _task(session, actor, "PA1", "Завершён t4")).id,
            agent_id=actor.id,
            status_key="in_progress",
            stop_requested_at=now,
            finished_at=now,
        )
    )
    await session.commit()

    try:
        answer = await pipeline_uc.status(session)
        assert answer["activeRuns"] == 2, "2 незавершённых не-чат прогона"
        assert answer["stoppingRuns"] == 1, "из них один с запросом на остановку"
        proj = {p["mnemonic"]: p for p in answer["projects"]}
        assert proj["PA1"]["stopping"] is True
        assert proj["PA2"]["stopping"] is False
    finally:
        await _cleanup_projects(session, "PA1")
        await _cleanup_projects(session, "PA2")


# --- AC-4.5.2.5: только не-архивные в projects/предупреждениях -----------------


async def test_ac_4_5_2_5_archive_excluded_from_status(session, tmp_path, client):
    from usecase.settings import pipeline as pipeline_uc

    # базлайн по паузам ДО создания проектов (досье §11 п.2): project не входит
    # в TRUNCATE — паузы, оставленные соседними тестами, не ломают абсолютный счётчик
    baseline_paused = (
        await session.execute(
            sa_text("SELECT count(*) FROM project WHERE paused AND NOT is_archived")
        )
    ).scalar_one()
    await _sandbox_project(session, "PA5", tmp_path)  # архив + пауза + missing
    await _set_path_state(session, "PA5", "missing", "деталь-5")
    await session.execute(
        sa_text(
            "UPDATE project SET is_archived = true, paused = true, paused_at = now(), "
            "pause_reason = 'архив' WHERE mnemonic = 'PA5'"
        )
    )
    await _sandbox_project(session, "PA6", tmp_path)  # живой на паузе
    await session.execute(
        sa_text(
            "UPDATE project SET paused = true, paused_at = now(), pause_reason = 'стоп' "
            "WHERE mnemonic = 'PA6'"
        )
    )
    await session.commit()
    try:
        answer = await pipeline_uc.status(session)
        mnemonics = [p["mnemonic"] for p in answer["projects"]]
        assert "PA5" not in mnemonics and "PA6" in mnemonics
        assert [w for w in answer["warnings"] if w.get("project") == "PA5"] == []
        assert answer["pausedProjects"] == baseline_paused + 1, "счётчик пауз — только вне архива"

        # перечень ВСЕХ проектов в /projects сохраняется — архивный на месте
        resp = await client.get("/api/v1/projects")
        assert resp.status_code == 200
        items = {it["mnemonic"]: it for it in resp.json()}
        assert items["PA5"]["isArchived"] is True
        assert items["PA5"]["isPaused"] is True
    finally:
        await _cleanup_projects(session, "PA5")
        await _cleanup_projects(session, "PA6")


# --- AC-4.5.2.6: смена пути сбрасывает состояние; правка названия не трогает ---


async def test_ac_4_5_2_6_path_edit_resets_other_edits_keep(session, tmp_path):
    from domain.model.validators import DomainError
    from usecase.settings.projects import update_project

    project = await _sandbox_project(session, "PD1", tmp_path)
    pid = project.id
    try:
        await _set_path_state(session, "PD1", "missing", "старая деталь")

        # смена пути: состояние сбрасывается в unknown, время и деталь чистятся
        new_path = str(tmp_path / "pd1_new")
        await update_project(session, pid, {"path": new_path})
        row = (
            await session.execute(
                sa_text(
                    "SELECT path, path_status, path_checked_at, path_detail "
                    "FROM project WHERE id = :i"
                ),
                {"i": pid},
            )
        ).one()
        assert row.path == new_path
        assert row.path_status == "unknown"
        assert row.path_checked_at is None
        assert row.path_detail is None

        # тот же путь (без смены) — состояние не трогается
        await _set_path_state(session, "PD1", "readonly", "деталь-1")
        await update_project(session, pid, {"path": new_path})
        row = (
            await session.execute(
                sa_text("SELECT path_status, path_detail FROM project WHERE id = :i"), {"i": pid}
            )
        ).one()
        assert (row.path_status, row.path_detail) == ("readonly", "деталь-1")

        # правка названия и описания — состояние пути не трогается
        await _set_path_state(session, "PD1", "missing", "деталь-2")
        await update_project(session, pid, {"name": "Новое имя", "description": "описание"})
        row = (
            await session.execute(
                sa_text(
                    "SELECT name, path_status, path_checked_at, path_detail "
                    "FROM project WHERE id = :i"
                ),
                {"i": pid},
            )
        ).one()
        assert row.name == "Новое имя"
        assert row.path_status == "missing"
        assert row.path_checked_at is not None
        assert row.path_detail == "деталь-2"

        # отказ правки (мнемоника неизменна) — состояние не меняется
        with pytest.raises(DomainError):
            await update_project(session, pid, {"mnemonic": "другая"})
        row = (
            await session.execute(
                sa_text("SELECT path_status, path_detail FROM project WHERE id = :i"), {"i": pid}
            )
        ).one()
        assert (row.path_status, row.path_detail) == ("missing", "деталь-2")
    finally:
        await _cleanup_projects(session, "PD1")


# --- AC-4.5.2.7: новые поля GET /projects -------------------------------------


async def test_ac_4_5_2_7_projects_list_new_fields(session, tmp_path, client, actor_id):
    from usecase.settings.projects import set_paused

    pe1 = await _sandbox_project(session, "PE1", tmp_path)
    await set_paused(session, pe1.id, actor_id, paused=True, reason="Заморозка")
    await _sandbox_project(session, "PE2", tmp_path)
    try:
        resp = await client.get("/api/v1/projects")
        assert resp.status_code == 200
        items = {it["mnemonic"]: it for it in resp.json()}
        paused = items["PE1"]
        assert paused["isPaused"] is True
        assert paused["pauseReason"] == "Заморозка"
        assert paused["pausedBy"] == "Алексей"
        assert paused["pausedAt"] is not None
        assert "T" in paused["pausedAt"] and paused["pausedAt"].endswith("+00:00")
        assert paused["pathStatus"] == "unknown"  # свежий проект — путь ещё не проверен
        assert paused["pathDetail"] is None
        for key in (
            "id",
            "name",
            "mnemonic",
            "path",
            "baseBranch",
            "isArchived",
            "description",
            "openCount",
        ):  # прежний состав сохраняется
            assert key in paused

        free = items["PE2"]
        assert free["isPaused"] is False
        assert free["pausedAt"] is None and free["pausedBy"] is None
        assert free["pauseReason"] is None
    finally:
        await _cleanup_projects(session, "PE1")
        await _cleanup_projects(session, "PE2")


async def test_ac_4_5_2_7_paused_by_null_after_author_deleted(session, tmp_path, client, actor_id):
    """Автор паузы удалён (FK ON DELETE SET NULL) → pausedBy null, без ошибки."""
    from usecase.settings.projects import set_paused

    pe3 = await _sandbox_project(session, "PE3", tmp_path)
    await set_paused(session, pe3.id, actor_id, paused=True, reason="призрак")
    # исход удаления автора: paused_by обнуляется на уровне БД (SET NULL) —
    # само удаление пользователя тянет журнал настроек, это вне скоупа теста
    await session.execute(sa_text("UPDATE project SET paused_by = NULL WHERE mnemonic = 'PE3'"))
    await session.commit()
    try:
        resp = await client.get("/api/v1/projects")
        items = {it["mnemonic"]: it for it in resp.json()}
        assert items["PE3"]["isPaused"] is True
        assert items["PE3"]["pausedBy"] is None
        assert items["PE3"]["pauseReason"] == "призрак"
        assert items["PE3"]["pausedAt"] is not None
    finally:
        await _cleanup_projects(session, "PE3")


# --- AC-4.5.2.8: GET /pipeline-paused прежний ответ ----------------------------


async def test_ac_4_5_2_8_pipeline_paused_unchanged(session, client):
    from usecase.settings import pipeline as pipeline_uc

    try:
        await _set_setting(session, "daemon.paused", "true")
        resp = await client.get("/api/v1/pipeline-paused")
        assert resp.status_code == 200
        assert resp.json() == {"paused": True}, "прежний ответ — ровно один ключ"
        assert (await pipeline_uc.status(session))["paused"] is True

        await _set_setting(session, "daemon.paused", "false")
        assert (await client.get("/api/v1/pipeline-paused")).json() == {"paused": False}
        assert (await pipeline_uc.status(session))["paused"] is False
    finally:
        await _set_setting(session, "daemon.paused", None)


# --- AC-4.5.2.9: stopGraceSeconds из базы; 0 → 0 -------------------------------


async def test_ac_4_5_2_9_stop_grace_seconds_from_db(session):
    from usecase.settings import pipeline as pipeline_uc

    try:
        await _set_setting(session, "daemon.stop_grace_seconds", "300")
        assert (await pipeline_uc.status(session))["stopGraceSeconds"] == 300

        await _set_setting(session, "daemon.stop_grace_seconds", "0")
        assert (await pipeline_uc.status(session))["stopGraceSeconds"] == 0

        await _set_setting(session, "daemon.stop_grace_seconds", None)  # ключа нет
        assert (await pipeline_uc.status(session))["stopGraceSeconds"] == 180

        await _set_setting(session, "daemon.stop_grace_seconds", "мусор")
        assert (await pipeline_uc.status(session))["stopGraceSeconds"] == 180
    finally:
        await _set_setting(session, "daemon.stop_grace_seconds", None)


# --- AC-4.5.2.10: НФТ §4.5.2.6 — бюджет запросов и время ответа ----------------


async def test_ac_4_5_2_10_nft_query_budget_20_projects(session, tmp_path, _test_db):
    from usecase.settings import pipeline as pipeline_uc

    for i in range(20):
        await session.execute(
            sa_text(
                "INSERT INTO project (id, name, mnemonic, path, is_archived) "
                "VALUES (gen_random_uuid(), :name, :m, :p, false)"
            ),
            {"name": f"НФТ проект {i}", "m": f"N{i:02d}", "p": f"/tmp/nft{i}"},
        )
    await session.commit()
    try:
        with _fs_denied() as fs_calls:
            with _query_counter(_test_db) as queries:
                answer = await pipeline_uc.status(session)
        assert fs_calls == [], "обращений к ФС быть не должно"
        assert len(answer["projects"]) >= 20, "все не-архивные проекты в массиве"
        assert len(queries) <= 6, (
            f"НФТ: ≤6 запросов независимо от числа проектов, выполнено {len(queries)}"
        )
    finally:
        await _cleanup_projects(session, "N")


async def test_ac_4_5_2_10_nft_latency_5_projects_100_runs(session, _test_db):
    from usecase.settings import pipeline as pipeline_uc

    for i in range(5):  # проекты прямым INSERT — git init для НФТ не нужен
        await session.execute(
            sa_text(
                "INSERT INTO project (id, name, mnemonic, path, is_archived) "
                "VALUES (gen_random_uuid(), :name, :m, :p, false)"
            ),
            {"name": f"НФТ-время {i}", "m": f"L{i}", "p": f"/tmp/nft-lat{i}"},
        )
    projects = (
        (await session.execute(sa_text("SELECT id FROM project WHERE mnemonic LIKE 'L%'")))
        .scalars()
        .all()
    )
    tt_id = (
        await session.execute(sa_text("SELECT id FROM task_type WHERE key = 'common_task'"))
    ).scalar_one()
    fv_id = (
        await session.execute(
            sa_text(
                "SELECT id FROM flow_version WHERE task_type_id = :t "
                "AND is_current AND is_published LIMIT 1"
            ),
            {"t": tt_id},
        )
    ).scalar_one()
    author_id = (
        await session.execute(sa_text("SELECT id FROM \"user\" WHERE name = 'Алексей'"))
    ).scalar_one()

    task_rows = []
    for n, pid in enumerate(projects):  # 5 проектов × 20 задач = 100 незавершённых прогонов
        for k in range(20):
            code = f"NFT-{n:02d}{k:02d}"
            task_rows.append(
                {
                    "project_id": pid,
                    "code": code,
                    "task_type_id": tt_id,
                    "title": f"НФТ {code}",
                    "description_md": "",
                    "status_key": "todo",
                    "flow_version_id": fv_id,
                    "priority": "low",
                    "author_id": author_id,
                    "retry_count": 0,
                    "rework_count": 0,
                    "m4_count": 0,
                }
            )
    await session.execute(
        sa_text(
            "INSERT INTO task (id, project_id, code, task_type_id, title, description_md, "
            "status_key, flow_version_id, priority, author_id, retry_count, rework_count, "
            "m4_count) VALUES (gen_random_uuid(), :project_id, :code, :task_type_id, :title, "
            ":description_md, :status_key, :flow_version_id, :priority, :author_id, "
            ":retry_count, :rework_count, :m4_count)"
        ),
        task_rows,
    )
    codes = [t["code"] for t in task_rows]
    from repository.models import Task

    ids = dict(
        (await session.execute(sa.select(Task.code, Task.id).where(Task.code.in_(codes)))).all()
    )
    run_rows = [
        {"task_id": ids[c], "agent_id": author_id, "status_key": "in_progress", "attempt_no": 1}
        for c in codes
    ]
    await session.execute(
        sa_text(
            "INSERT INTO task_run (id, task_id, agent_id, status_key, attempt_no) "
            "VALUES (gen_random_uuid(), :task_id, :agent_id, :status_key, :attempt_no)"
        ),
        run_rows,
    )
    await session.commit()
    try:
        await pipeline_uc.status(session)  # прогрев (пул, планы запросов)
        start = time.perf_counter()
        answer = await pipeline_uc.status(session)
        elapsed = time.perf_counter() - start
        assert answer["activeRuns"] == 100, "все 100 незавершённых прогонов учтены"
        assert elapsed < 0.2, f"НФТ: статус ≤200 мс, замер {elapsed * 1000:.0f} мс"
    finally:
        await _cleanup_projects(session, "L")  # задачи/прогоны уносит CASCADE
