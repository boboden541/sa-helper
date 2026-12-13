"""Шаг тика демона — проверка пути всех не-архивных проектов (СТ FNR_17 §4.2.1).

AC-4.2.1.1–4: состояния ok/missing/readonly/unknown + уведомления о потере и
восстановлении доступности (код уведомления — мнемоника проекта).
AC-4.2.1.5–8: предел 5 с → unknown без остановки тика; архивные не проверяются;
шаг выполняется на глобальной паузе; удаление проекта между чтением и записью.
НФТ §4.2.1.5.3-4: ≤ 2 обращения к БД за шаг; ровно 1 проверка каталога на проект.
Дополнительно: переход В unknown уведомление не трогает (СТ п. 7), unknown → ok
снимает — путь только что проверен и доступен (AH-306); зависшие проверки сидят
в выделенном пуле шага — default executor демона (мост, соседние шаги) остаётся
живым (ревью B1).

Root-нюанс (досье AH-282 §7): тесты и демон работают от root — chmod 0500
не даёт readonly, поэтому readonly воспроизводится подменой os в модуле
проверки (формула СТ не меняется).
"""

from __future__ import annotations

import asyncio
import datetime as dt
import os
import shutil
import tempfile
import threading
import time
import types
import uuid

import pytest
import sqlalchemy as sa
from repository.models import Project
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from daemon.config import load_daemon_settings
from daemon.scheduler.scheduler import Daemon

PATH_CHECK = "daemon.path_check"


def _maker(engine):
    return async_sessionmaker(engine, expire_on_commit=False)


def _url() -> str:
    """URL тестовой БД — из TEST_DATABASE_URL (контест), как в соседних тестах."""
    return os.environ.get(
        "TEST_DATABASE_URL",
        "postgresql+asyncpg://harness:harness@localhost:5433/ai_harness_test",
    )


# герметичность: операционные таблицы (тот же список, что у conftest.session) —
# project в списке НЕТ: сид-проект 'AH' и справочники живут между тестами
# (conftest: «справочники живут»); свои строки сеются с мнемониками PP… и
# убираются адресно (_CLEAN_PROJECTS), иначе CASCADE-усечение project стирало
# сид и роняло все последующие тесты на project 'AH' (22 падения прогона 10.12)
_TRUNCATE = (
    "TRUNCATE task, task_run, task_tag, tag, chronicle, notification, "
    "assignment, task_relation, task_run_log, dead_mnemonic RESTART IDENTITY CASCADE"
)
_CLEAN_PROJECTS = "DELETE FROM project WHERE mnemonic LIKE 'PP%'"


@pytest.fixture
async def hengine(_test_db):
    """Свой движок на цикле теста + dispose и зачистка брошенных транзакций
    (по образцу test_pause_freeze.py — иначе тесты вешают соседей)."""
    eng = create_async_engine(_url())
    async with _maker(eng)() as s:
        await s.execute(sa.text(_TRUNCATE))
        await s.execute(sa.text(_CLEAN_PROJECTS))
        await s.commit()
    yield eng
    # уборка ПОСЛЕ теста тоже: PP-проекты и их уведомления не должны видеть
    # соседи (mirroring/отбор кандидатов считают все не-архивные проекты)
    async with _maker(eng)() as s:
        await s.execute(sa.text(_TRUNCATE))
        await s.execute(sa.text(_CLEAN_PROJECTS))
        await s.commit()
    await eng.dispose()
    import asyncpg

    admin_url = _url().replace("+asyncpg", "").rsplit("/", 1)[0] + "/ai_harness"
    aconn = await asyncpg.connect(admin_url)
    try:
        await aconn.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
            "WHERE datname = $1 AND pid <> pg_backend_pid() "
            "AND state = 'idle in transaction'",
            _url().rsplit("/", 1)[-1],
        )
    finally:
        await aconn.close()


async def _add_projects(
    eng,
    paths: list[str],
    *,
    archived: bool = False,
    status: str = "unknown",
    checked_at: dt.datetime | None = None,
) -> list[dict]:
    out: list[dict] = []
    async with _maker(eng)() as s:
        for i, path in enumerate(paths):
            mnemonic = f"PP{i:02d}"
            proj = Project(
                name=f"Проект {i}",
                mnemonic=mnemonic,
                path=path,
                is_archived=archived,
                path_status=status,
                path_checked_at=checked_at,
            )
            s.add(proj)
            await s.flush()
            out.append({"id": proj.id, "mnemonic": mnemonic, "path": path})
        await s.commit()
    return out


async def _project_row(eng, project_id) -> dict:
    async with _maker(eng)() as s:
        row = await s.execute(
            sa.text("SELECT path_status, path_checked_at, path_detail FROM project WHERE id = :i"),
            {"i": project_id},
        )
        if row.rowcount == 0:
            return {}
        return dict(row.mappings().one())


async def _notifications(eng, mnemonic: str | None = None) -> list[dict]:
    async with _maker(eng)() as s:
        if mnemonic:
            rows = (
                (
                    await s.execute(
                        sa.text(
                            "SELECT code, event_key, message, tech_detail, resolved_at "
                            "FROM notification WHERE code = :m ORDER BY created_at"
                        ),
                        {"m": mnemonic},
                    )
                )
                .mappings()
                .all()
            )
        else:
            rows = (
                (
                    await s.execute(
                        sa.text(
                            "SELECT code, event_key, message, tech_detail, resolved_at "
                            "FROM notification ORDER BY created_at"
                        )
                    )
                )
                .mappings()
                .all()
            )
    return [dict(r) for r in rows]


def _tmpdir() -> str:
    return tempfile.mkdtemp(prefix="pp-ok-")


def _fake_os(seen: list[str], *, isdir: bool = True, writable: bool = True):
    """Подмена os в модуле проверки: записывает проверенный путь в seen.

    Root-нюанс: os.access(W_OK) от root всегда True — readonly задаётся
    явно (writable=False); isdir подменяется для сценария missing без гонок.
    """
    real = os

    class _FakeOS:
        W_OK = real.W_OK
        R_OK = real.R_OK
        path = types.SimpleNamespace(
            isdir=lambda p: (seen.append(str(p)), isdir)[1],
        )

        @staticmethod
        def access(p, mode) -> bool:
            return writable

    return _FakeOS


def _daemon(eng) -> Daemon:
    from daemon.runner.fake_runner import FakeRunner

    return Daemon(_maker(eng), FakeRunner())


async def _set_paused(eng, paused: bool) -> None:
    async with _maker(eng)() as s:
        await s.execute(
            sa.text(
                "INSERT INTO app_setting (key, value) VALUES ('daemon.paused', :v) "
                "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value"
            ),
            {"v": "true" if paused else "false"},
        )
        await s.commit()


# --- формула проверки (модуль path_check, СТ §4.2.1.2.2-3) ------------------


def test_check_directory_states(monkeypatch):
    """ok/missing/readonly с деталями строго по СТ §4.2.1.2.3."""
    import daemon.path_check as pc

    host = "/Users/me/Проекты/foo"
    seen: list[str] = []

    monkeypatch.setattr(pc, "os", _fake_os(seen, isdir=True, writable=True))
    assert pc.check_directory(host) == ("ok", "")

    monkeypatch.setattr(pc, "os", _fake_os(seen, isdir=False))
    assert pc.check_directory(host) == ("missing", f"Каталог не существует: {host}")

    monkeypatch.setattr(pc, "os", _fake_os(seen, isdir=True, writable=False))
    assert pc.check_directory(host) == ("readonly", f"Нет права записи: {host}")


def test_check_directory_translates_host_path(monkeypatch, tmp_path):
    """Путь «как на компьютере» проверяется по host_to_container (СТ §4.2.1.2.2)."""
    import daemon.path_check as pc

    host_root = tmp_path / "hosthome"
    host_root.mkdir()
    monkeypatch.setenv("HARNESS_HOST_HOME", str(host_root))
    monkeypatch.setenv("HARNESS_CONTAINER_HOME", "/app/host-home")
    seen: list[str] = []
    monkeypatch.setattr(pc, "os", _fake_os(seen, isdir=True))
    status, detail = pc.check_directory(str(host_root / "proj"))
    assert status == "ok" and detail == ""
    assert seen == ["/app/host-home/proj"]


def test_check_directory_os_failure_is_unknown(monkeypatch):
    """Неожиданный отказ проверки → unknown с текстом отказа (СТ §4.2.1.2.3d)."""
    import daemon.path_check as pc

    class _FailingPath:
        @staticmethod
        def isdir(p):
            raise OSError("Стек отказал")

    fake = types.SimpleNamespace(W_OK=os.W_OK, path=_FailingPath, access=lambda p, m: True)
    monkeypatch.setattr(pc, "os", fake)
    status, detail = pc.check_directory("/Users/me/foo")
    assert status == "unknown" and "Стек отказал" in detail


# --- AC-4.2.1.1: каталог есть и доступен на запись → ok ---------------------


async def test_ac_421_1_ok_state_written(hengine):
    tmp = _tmpdir()
    try:
        stale = dt.datetime(2000, 1, 1, tzinfo=dt.timezone.utc)
        (proj,) = await _add_projects(hengine, [tmp], checked_at=stale)
        summary = await _daemon(hengine).tick()

        row = await _project_row(hengine, proj["id"])
        assert row["path_status"] == "ok"
        assert row["path_detail"] == ""
        assert row["path_checked_at"] is not None
        assert row["path_checked_at"] != stale
        age = (dt.datetime.now(dt.timezone.utc) - row["path_checked_at"]).total_seconds()
        assert age < 60
        # шаг проверяет ВСЕ не-архивные проекты (в БД живёт и сид-проект AH) —
        # считаем только свой
        assert summary["project_paths"]["checked"] >= 1
        assert summary["project_paths"]["ok"] >= 1
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# --- AC-4.2.1.2: каталог удалён → missing + уведомление (один раз) ----------


async def test_ac_421_2_missing_raises_notification_once(hengine):
    gone = os.path.join(tempfile.gettempdir(), f"pp-gone-{uuid.uuid4().hex}")
    assert not os.path.exists(gone)
    try:
        (proj,) = await _add_projects(hengine, [gone])
        daemon = _daemon(hengine)
        await daemon.tick()

        row = await _project_row(hengine, proj["id"])
        assert row["path_status"] == "missing"
        assert row["path_detail"] == f"Каталог не существует: {gone}"

        notifs = await _notifications(hengine, proj["mnemonic"])
        assert len(notifs) == 1
        n = notifs[0]
        assert n["event_key"] == "provider_or_path_down"
        assert n["code"] == proj["mnemonic"]
        assert n["message"] == (
            f"Путь проекта {proj['mnemonic']} недоступен: Каталог не существует: {gone}"
        )
        assert n["resolved_at"] is None

        # повторный тик не плодит уведомлений (AC-4.2.1.2)
        await daemon.tick()
        assert len(await _notifications(hengine, proj["mnemonic"])) == 1
    finally:
        shutil.rmtree(gone, ignore_errors=True)


# --- AC-4.2.1.3: каталог восстановлен → ok, уведомление снято ---------------


async def test_ac_421_3_recovery_resolves_notification(hengine):
    path = os.path.join(tempfile.gettempdir(), f"pp-recover-{uuid.uuid4().hex}")
    try:
        (proj,) = await _add_projects(hengine, [path])
        daemon = _daemon(hengine)
        await daemon.tick()  # каталог отсутствует → missing + уведомление
        assert len(await _notifications(hengine, proj["mnemonic"])) == 1

        os.makedirs(path)  # восстановление
        summary = await daemon.tick()

        row = await _project_row(hengine, proj["id"])
        assert row["path_status"] == "ok"
        notifs = await _notifications(hengine, proj["mnemonic"])
        assert len(notifs) == 1 and notifs[0]["resolved_at"] is not None
        assert summary["project_paths"]["ok"] >= 1
    finally:
        shutil.rmtree(path, ignore_errors=True)


# --- СТ §4.2.1.2.7 + AH-306: переходы с unknown ------------------------------
# В unknown (ok|missing|readonly → unknown) уведомление не трогается (п. 7):
# таймаут/отказ ОС — не «восстановление». unknown → ok — путь только что
# проверен и доступен (правка пути на существующий каталог сбрасывает
# path_status в unknown) — открытое path-уведомление снимается (AH-306).


async def test_unknown_transition_open_until_ok_resolves(hengine, monkeypatch):
    """Открытое missing-уведомление живёт через переход в unknown (СТ п. 7) и
    снимается на unknown → ok (AH-306): демон проверил путь и получил ok —
    уведомление по этой мнемонике устарело. unknown — и «проверка не
    завершилась», и отказ ОС, и сброс при правке пути — ветка перехода одна."""
    import daemon.path_check as pc

    path = os.path.join(tempfile.gettempdir(), f"pp-unknown-{uuid.uuid4().hex}")
    try:
        (proj,) = await _add_projects(hengine, [path])
        real_check = pc.check_directory
        daemon = _daemon(hengine)
        await daemon.tick()  # каталога нет: unknown → missing, уведомление поднято
        assert len(await _notifications(hengine, proj["mnemonic"])) == 1

        # проверка не завершилась (здесь — быстрый unknown вместо 5-с таймаута)
        monkeypatch.setattr(pc, "check_directory", lambda p: ("unknown", pc.UNKNOWN_TIMEOUT_DETAIL))
        await daemon.tick()
        notifs = await _notifications(hengine, proj["mnemonic"])
        assert len(notifs) == 1 and notifs[0]["resolved_at"] is None
        row = await _project_row(hengine, proj["id"])
        assert row["path_status"] == "unknown"

        monkeypatch.setattr(pc, "check_directory", real_check)
        os.makedirs(path)  # восстановление: unknown → ok
        await daemon.tick()
        row = await _project_row(hengine, proj["id"])
        assert row["path_status"] == "ok"
        notifs = await _notifications(hengine, proj["mnemonic"])
        assert len(notifs) == 1 and notifs[0]["resolved_at"] is not None, (
            "unknown→ok снимает открытое path-уведомление (AH-306)"
        )
    finally:
        shutil.rmtree(path, ignore_errors=True)


async def test_ok_to_ok_leaves_open_notification_alone(hengine):
    """Установившийся режим ok → ok уведомление не трогает: ветка снимания —
    только на переходе (AH-306: previous=ok, new=ok → resolve не вызывается).
    Состояние «ok + открытое path-уведомление» — ровно то, при котором
    безусловный resolve по факту ok ошибочно закрыл бы чужое/зависшее."""
    tmp = _tmpdir()
    try:
        (proj,) = await _add_projects(hengine, [tmp], status="ok")
        async with _maker(hengine)() as s:
            await s.execute(
                sa.text(
                    "INSERT INTO notification (id, code, event_key, message) "
                    "VALUES (:i, :m, 'provider_or_path_down', 'Путь проекта недоступен')"
                ),
                {"i": uuid.uuid4(), "m": proj["mnemonic"]},
            )
            await s.commit()

        await _daemon(hengine).tick()

        row = await _project_row(hengine, proj["id"])
        assert row["path_status"] == "ok"
        notifs = await _notifications(hengine, proj["mnemonic"])
        assert len(notifs) == 1 and notifs[0]["resolved_at"] is None, (
            "ok→ok уведомление не снимает — снимает только переход"
        )
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# --- AC-4.2.1.4: каталог только для чтения → readonly + уведомление ---------


async def test_ac_421_4_readonly_raises_notification(hengine, monkeypatch):
    import daemon.path_check as pc

    tmp = _tmpdir()
    try:
        (proj,) = await _add_projects(hengine, [tmp])
        seen: list[str] = []
        # root-нюанс (досье §7): chmod от root не работает — подменяем os
        monkeypatch.setattr(pc, "os", _fake_os(seen, isdir=True, writable=False))
        await _daemon(hengine).tick()

        row = await _project_row(hengine, proj["id"])
        assert row["path_status"] == "readonly"
        assert row["path_detail"] == f"Нет права записи: {tmp}"
        notifs = await _notifications(hengine, proj["mnemonic"])
        assert len(notifs) == 1
        assert notifs[0]["event_key"] == "provider_or_path_down"
        assert notifs[0]["code"] == proj["mnemonic"]
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# --- AC-4.2.1.5: проверка дольше 5 с → unknown, тик ≤ 6 с -------------------


async def test_ac_421_5_timeout_unknown_and_tick_finishes(hengine, monkeypatch):
    import daemon.path_check as pc

    tmp = _tmpdir()
    release = threading.Event()
    try:
        (proj,) = await _add_projects(hengine, [tmp])

        def slow_check(host_path: str) -> tuple[str, str]:
            # threading.Event, а не sleep(60): поток выделенного executor'а
            # шага должен освободиться сразу после теста (досье §7)
            release.wait(timeout=60)
            return ("ok", "")

        monkeypatch.setattr(pc, "check_directory", slow_check)
        daemon = _daemon(hengine)
        started = time.monotonic()
        try:
            summary = await daemon.tick()
        finally:
            release.set()
        elapsed = time.monotonic() - started
        assert elapsed <= 6, f"тик занял {elapsed:.1f} с — предел СТ 6 с"

        row = await _project_row(hengine, proj["id"])
        assert row["path_status"] == "unknown"
        assert row["path_detail"] == "Проверка не завершилась за 5 секунд"

        # поздний результат не перезаписывает (СТ §4.2.1.2.5): сопрограмма
        # отменена до записи — завершившийся после лимита поток ничего не меняет
        await asyncio.sleep(0.3)
        row = await _project_row(hengine, proj["id"])
        assert row["path_status"] == "unknown"
        assert row["path_detail"] == "Проверка не завершилась за 5 секунд"

        # остальные шаги тика выполнены: summary полный, heartbeat записан
        assert summary["paused"] is False
        assert "launched" in summary and "mirrored" in summary
        assert summary["project_paths"]["timed_out"] is True
        async with _maker(hengine)() as s:
            hb = (
                await s.execute(
                    sa.text("SELECT value FROM app_setting WHERE key = 'daemon:heartbeat'")
                )
            ).scalar_one_or_none()
        assert hb, "heartbeat демона должен обновляться даже при зависшей проверке"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# --- Ревью B1: зависшие проверки не морят default executor демона ------------


async def test_b1_hung_checks_leave_default_executor_alive(hengine, monkeypatch):
    """Массовое зависание проверок (одна сетевая папка на все проекты) сидит в
    ВЫДЕЛЕННОМ пуле шага: тик завершается по лимиту, а default executor —
    общий для цикла (мост sync_bridge, to_thread соседних шагов) — остаётся
    живым. До B1 проверки шли через asyncio.to_thread: 40 зависших проектов
    насыщают default пул (max 32 воркера), await моста встаёт навсегда."""
    import daemon.path_check as pc

    tmp = _tmpdir()
    release = threading.Event()
    try:
        # 40 > 32 (потолок default executor'а) — насыщение на любом хосте
        await _add_projects(hengine, [tmp] * 40)

        def hung_check(host_path: str) -> tuple[str, str]:
            release.wait(timeout=60)
            return ("ok", "")

        monkeypatch.setattr(pc, "check_directory", hung_check)
        daemon = _daemon(hengine)
        started = time.monotonic()
        tick_task = asyncio.create_task(daemon.tick())
        await asyncio.sleep(1.0)  # шаг в разгаре: воркеры пула шага заняты
        # мост и прочие шаги тикают через asyncio.to_thread — он обязан жить:
        await asyncio.wait_for(asyncio.to_thread(time.sleep, 0.05), timeout=2.0)
        summary = await tick_task
        elapsed = time.monotonic() - started
        assert elapsed <= 6, f"тик занял {elapsed:.1f} с — предел СТ 6 с"
        assert summary["project_paths"]["timed_out"] is True
        assert summary["project_paths"]["unknown"] >= 40
    finally:
        release.set()
        shutil.rmtree(tmp, ignore_errors=True)


# --- AC-4.2.1.6: архивный проект не проверяется ------------------------------


async def test_ac_421_6_archived_project_not_checked(hengine, monkeypatch):
    import daemon.path_check as pc

    tmp = _tmpdir()
    try:
        stale = dt.datetime(2000, 1, 1, tzinfo=dt.timezone.utc)
        (proj,) = await _add_projects(hengine, [tmp], archived=True, checked_at=stale)
        calls: list[str] = []
        real = pc.check_directory

        def counting(host_path: str) -> tuple[str, str]:
            calls.append(host_path)
            return real(host_path)

        monkeypatch.setattr(pc, "check_directory", counting)
        daemon = _daemon(hengine)
        await daemon.tick()
        await daemon.tick()

        row = await _project_row(hengine, proj["id"])
        assert row["path_status"] == "unknown"
        assert row["path_checked_at"] == stale
        # каталог архивного не открывался ни разу (чужие не-архивные проекты —
        # сид AH — проверяются, их вызовы не в счёт)
        assert [c for c in calls if c == tmp] == []
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# --- AC-4.2.1.7: на глобальной паузе шаг выполняется -------------------------


async def test_ac_421_7_step_runs_on_global_pause(hengine):
    tmp = _tmpdir()
    try:
        (proj,) = await _add_projects(hengine, [tmp])
        await _set_paused(hengine, True)
        try:
            summary = await _daemon(hengine).tick()
            assert summary["paused"] is True
            row = await _project_row(hengine, proj["id"])
            assert row["path_status"] == "ok", "на паузе состояние пути обновляется"
            assert row["path_checked_at"] is not None
        finally:
            await _set_paused(hengine, False)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# --- AC-4.2.1.8: проект удалён между чтением и записью -----------------------


async def test_ac_421_8_project_deleted_between_read_and_write(hengine, monkeypatch):
    import daemon.path_check as pc

    alive_dir = _tmpdir()
    victim_mnemonic = "PP01"
    victim_path = os.path.join(tempfile.gettempdir(), f"pp-victim-{uuid.uuid4().hex}")
    try:
        rows = await _add_projects(hengine, [alive_dir, victim_path])
        real = pc.check_directory

        def deleting_check(host_path: str) -> tuple[str, str]:
            if host_path == victim_path:

                async def _delete():
                    eng2 = create_async_engine(_url())
                    try:
                        async with _maker(eng2)() as s:
                            await s.execute(
                                sa.text("DELETE FROM project WHERE mnemonic = :m"),
                                {"m": victim_mnemonic},
                            )
                            await s.commit()
                    finally:
                        await eng2.dispose()

                asyncio.run(_delete())  # удаление ПОСЛЕ чтения списка, ДО записи
            return real(host_path)

        monkeypatch.setattr(pc, "check_directory", deleting_check)
        summary = await _daemon(hengine).tick()  # не должно упасть (AC-4.2.1.8)

        row = await _project_row(hengine, rows[0]["id"])
        assert row["path_status"] == "ok", "остальные проекты записаны"
        async with _maker(hengine)() as s:
            gone = (
                await s.execute(
                    sa.text("SELECT id FROM project WHERE mnemonic = :m"),
                    {"m": victim_mnemonic},
                )
            ).scalar_one_or_none()
        assert gone is None
        assert summary["project_paths"]["checked"] >= 2
    finally:
        shutil.rmtree(alive_dir, ignore_errors=True)


# --- НФТ §4.2.1.5.3: ≤ 2 обращения к БД за шаг -------------------------------


async def test_nft_query_budget_two_statements(hengine):
    tmp = _tmpdir()
    try:
        # Установившийся режим: все не-архивные проекты в ok — и свои 20, и сид
        # AH (сеется unknown по умолчанию, его демо-каталог существует). После
        # AH-306 unknown → ok снимает уведомление отдельным UPDATE notification —
        # бюджет 2 сломался бы на первом же переходе
        await _add_projects(hengine, [tmp] * 20, status="ok")
        async with _maker(hengine)() as s:
            await s.execute(sa.text("UPDATE project SET path_status = 'ok'"))
            await s.commit()
            cfg = await load_daemon_settings(s)

        seen: set[str] = set()

        def _track(_conn, _cursor, statement, _parameters, _context, _executemany):
            seen.add(" ".join(statement.split()))

        sa.event.listen(hengine.sync_engine, "before_cursor_execute", _track)
        try:
            async with _maker(hengine)() as s:
                await _daemon(hengine)._tick_project_paths(s, cfg)
        finally:
            sa.event.remove(hengine.sync_engine, "before_cursor_execute", _track)

        assert len(seen) <= 2, f"обращений к БД за шаг: {sorted(seen)}"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# --- НФТ §4.2.1.5.4: ровно 1 проверка каталога на проект за тик --------------


async def test_nft_one_disk_check_per_project(hengine, monkeypatch):
    import daemon.path_check as pc

    tmp = _tmpdir()
    try:
        await _add_projects(hengine, [tmp] * 20)
        calls: list[str] = []
        real = pc.check_directory

        def counting(host_path: str) -> tuple[str, str]:
            calls.append(host_path)
            return real(host_path)

        monkeypatch.setattr(pc, "check_directory", counting)
        daemon = _daemon(hengine)
        await daemon.tick()
        await daemon.tick()
        await daemon.tick()

        # ровно 1 проверка каталога на проект за тик (НФТ §4.2.1.5.4): свои
        # 20 проектов × 3 тика = 60; сид-проект AH проверяется тоже — не в счёт
        mine = [c for c in calls if c == tmp]
        assert len(mine) == 60, f"проверок каталога за 3 тика: {len(mine)}"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
