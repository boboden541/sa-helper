"""Принудительная остановка составляет запасной документ передачи
(СТ FNR_17 §4.3.3.2 п.8, AH-326): остановка прогона демоном (свип тика —
раннер без доставки / истёк grace / удаление проекта) обязана составить
документ из фактов (пометка «Составлен демоном»: время работы, открытые
пункты чеклиста, состояние рабочей копии, последние действия) и сохранить
в оба места — файл `.harness/handoffs/<код>.md` и запись task_artifact
kind=handoff (версия max+1, лимит 20000), с ветвлениями п.9/п.10 (каталог
недоступен / у проекта нет пути — запись есть, файла нет, пометка в хронике).
cwd составителя — контейнерный путь (НАХОДКА-1 qa_report v2): project.path
хранится «как на компьютере», git-факт доступен только по host_to_container.

Паттерн — test_tick_stops (живые сопрограммы прямо в daemon._active, раннер
не участвует) + test_handoff_document (путь проекта, файл, хроника).
"""

from __future__ import annotations

import os
import uuid

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import create_async_engine

from daemon.scheduler.scheduler import Daemon
from tests.daemon.test_handoff_document import _set_project_path
from tests.daemon.test_tick_stops import (
    _agent_id,
    _chronicles,
    _finish,
    _make_run,
    _maker,
    _open_question,
    _pause_project,
    _plant,
    _ready_task,
    _run_row,
    _run_step,
)


def _test_url() -> str:
    return os.environ.get(
        "TEST_DATABASE_URL", "postgresql+asyncpg://harness:harness@localhost:5433/ai_harness_test"
    )


async def _one(eng, sql: str, params: dict | None = None):
    async with _maker(eng)() as s:
        return (await s.execute(sa.text(sql), params or {})).one()


async def _open_checklist_item(eng, task_id: str, text: str) -> None:
    """Открытый пункт чеклиста разработчика — материал запасного документа."""
    async with _maker(eng)() as s:
        chk = (
            await s.execute(
                sa.text(
                    "INSERT INTO checklist (id, task_id, kind) "
                    "VALUES (gen_random_uuid(), :t, 'developer') RETURNING id"
                ),
                {"t": uuid.UUID(task_id)},
            )
        ).scalar_one()
        await s.execute(
            sa.text(
                "INSERT INTO checklist_item (id, checklist_id, position, kind, text, status) "
                "VALUES (gen_random_uuid(), :c, 1, 'item', :x, 'in_progress')"
            ),
            {"c": chk, "x": text},
        )
        await s.commit()


async def _run_log(eng, run_id: str, seq: int, text: str) -> None:
    """Действие в логе прогона — «последние действия» запасного документа."""
    async with _maker(eng)() as s:
        await s.execute(
            sa.text(
                "INSERT INTO task_run_log (id, run_id, seq, kind, text) "
                "VALUES (gen_random_uuid(), :r, :seq, 'tool', :x)"
            ),
            {"r": uuid.UUID(run_id), "seq": seq, "x": text},
        )
        await s.commit()


async def _handoff_row(eng, task_id: str):
    return await _one(
        eng,
        "SELECT version, body_md FROM task_artifact "
        "WHERE task_id = :t AND kind = 'handoff' ORDER BY version DESC LIMIT 1",
        {"t": uuid.UUID(task_id)},
    )


# ------------------------------------------------------------------- AC-1


async def test_force_stop_composes_fallback_handoff(_test_db, tmp_path):
    """Force-stop со стоп-запросом (раннер без доставки, пауза проекта):
    запись handoff v1 «Составлен демоном» (время работы, открытый пункт,
    состояние копии, действия лога) + файл .harness/handoffs/<код>.md; прогон
    «прерван»/paused, stopped_at, резерв снят, вопрос закрыт, хроника — с
    указанием принудительной остановки."""
    eng = create_async_engine(_test_url())
    daemon = None
    maker = _maker(eng)
    try:
        _, code = await _ready_task(_test_db)
        repo = tmp_path / "repo"
        repo.mkdir()
        await _set_project_path(eng, str(repo))
        agent = await _agent_id(maker)
        from daemon.runner.fake_runner import FakeRunner

        daemon = Daemon(maker, FakeRunner())  # can_deliver_stop=False → force в тот же тик
        task_id, run_id = await _make_run(eng, code, agent)
        _plant(daemon, run_id, code, agent)
        await _open_question(eng, task_id, run_id)
        await _open_checklist_item(eng, task_id, "дописать тесты force-stop")
        await _run_log(eng, run_id, 1, "Edit stops.py — правка ветки остановки")
        await _pause_project(eng, "AH", True)

        requested, stopped = await _run_step(daemon, maker)

        assert requested == 1 and stopped == 1
        ver, body = await _handoff_row(eng, task_id)
        assert ver == 1, f"записи handoff v1 нет (баг AH-326): {ver}"
        assert "Составлен демоном" in body, "нет пометки «Составлен демоном»"
        assert "дописать тесты force-stop" in body, "открытый пункт чеклиста не вошёл"
        assert "Edit stops.py" in body, "последние действия из лога не вошли"
        assert "Время работы" in body and "Состояние рабочей копии" in body
        doc_path = repo / ".harness" / "handoffs" / f"{code}.md"
        assert doc_path.is_file(), f"файла документа нет: {doc_path} (баг AH-326)"
        assert doc_path.read_text(encoding="utf-8") == body
        run = await _run_row(maker, run_id)
        assert run.outcome == "interrupted" and run.reason_code == "paused"
        assert run.stopped_at is not None and run.finished_at is not None
        async with maker() as s:
            from repository.models import Task

            task = (
                await s.execute(sa.select(Task).where(Task.id == uuid.UUID(task_id)))
            ).scalar_one()
            assert task.reserved_by is None, "резерв снят"
            assert task.retry_count == 0, "попытка не списана"
            q_status = (
                await s.execute(
                    sa.text("SELECT status FROM task_question WHERE run_id = :r"),
                    {"r": uuid.UUID(run_id)},
                )
            ).scalar_one()
        assert q_status == "open", "вопрос переживает прогон (решение владельца 22.12)"
        chron = await _chronicles(maker, task_id)
        assert any("Документ передачи составлен демоном" in m for m in chron), (
            f"в хронике нет пометки о документе демона: {chron}"
        )
    finally:
        await _finish(eng, daemon, _maker(_test_db))


# ------------------------------------------------------------------- AC-2


async def test_force_stop_second_stop_makes_v2_and_overwrites_file(_test_db, tmp_path):
    """Повторная принудительная остановка той же задачи (перезапуск после
    паузы и снова пауза): запись v2 (max+1), файл перезаписан текстом v2."""
    eng = create_async_engine(_test_url())
    daemon = None
    maker = _maker(eng)
    try:
        _, code = await _ready_task(_test_db)
        repo = tmp_path / "repo"
        repo.mkdir()
        await _set_project_path(eng, str(repo))
        agent = await _agent_id(maker)
        from daemon.runner.fake_runner import FakeRunner

        daemon = Daemon(maker, FakeRunner())
        await _pause_project(eng, "AH", True)

        task_id_1, run_id_1 = await _make_run(eng, code, agent)
        _plant(daemon, run_id_1, code, agent)
        await _run_log(eng, run_id_1, 1, "Read handoff.py — первая сессия")
        requested, stopped = await _run_step(daemon, maker)
        assert requested == 1 and stopped == 1
        ver_1, body_1 = await _handoff_row(eng, task_id_1)
        assert ver_1 == 1 and "первая сессия" in body_1

        # перезапуск: резерв свободен — второй прогон по той же задаче
        task_id_2, run_id_2 = await _make_run(eng, code, agent)
        assert task_id_2 == task_id_1, "та же задача"
        _plant(daemon, run_id_2, code, agent)
        await _run_log(eng, run_id_2, 1, "Edit stops.py — вторая сессия")
        requested, stopped = await _run_step(daemon, maker)
        assert requested == 1 and stopped == 1

        ver_2, body_2 = await _handoff_row(eng, task_id_2)
        assert ver_2 == 2, f"повторная остановка должна дать v2 (max+1), got v{ver_2}"
        assert "вторая сессия" in body_2 and "первая сессия" not in body_2
        doc_path = repo / ".harness" / "handoffs" / f"{code}.md"
        assert doc_path.is_file()
        assert doc_path.read_text(encoding="utf-8") == body_2, "файл перезаписан текстом v2"
        async with _maker(eng)() as s:
            versions = (
                (
                    await s.execute(
                        sa.text(
                            "SELECT version FROM task_artifact WHERE task_id = :t "
                            "AND kind = 'handoff' ORDER BY version"
                        ),
                        {"t": uuid.UUID(task_id_2)},
                    )
                )
                .scalars()
                .all()
            )
        assert versions == [1, 2], f"обе записи хранятся: {versions}"
    finally:
        await _finish(eng, daemon, _maker(_test_db))


# ------------------------------------------------------- СТ §4.3.3.2 п.9


async def test_force_stop_unavailable_dir_record_without_file(_test_db, tmp_path):
    """Каталог документа недоступен (путь проекта — существующий файл):
    запись артефакта есть, файла нет, в хронике пометка о файле; закрытие
    прогона не падает."""
    eng = create_async_engine(_test_url())
    daemon = None
    maker = _maker(eng)
    try:
        _, code = await _ready_task(_test_db)
        blocker = tmp_path / "not_a_dir"
        blocker.write_text("x", encoding="utf-8")
        await _set_project_path(eng, str(blocker))
        agent = await _agent_id(maker)
        from daemon.runner.fake_runner import FakeRunner

        daemon = Daemon(maker, FakeRunner())
        task_id, run_id = await _make_run(eng, code, agent)
        _plant(daemon, run_id, code, agent)
        await _run_log(eng, run_id, 1, "Read stops.py")
        await _pause_project(eng, "AH", True)

        requested, stopped = await _run_step(daemon, maker)

        assert requested == 1 and stopped == 1
        ver, body = await _handoff_row(eng, task_id)
        assert ver == 1 and "Составлен демоном" in body, "запись handoff есть без файла"
        doc_path = blocker / ".harness" / "handoffs" / f"{code}.md"
        assert not doc_path.exists(), "файла быть не должно"
        chron = await _chronicles(maker, task_id)
        assert any("не записан" in m for m in chron), f"пометки о файле нет: {chron}"
        run = await _run_row(maker, run_id)
        assert run.outcome == "interrupted" and run.reason_code == "paused"
        assert run.finished_at is not None, "закрытие прогона не блокируется сбоем файла"
    finally:
        await _finish(eng, daemon, _maker(_test_db))


# ------------------------------------------------------- СТ §4.3.3.2 п.10


async def test_force_stop_no_project_path_record_only(_test_db, tmp_path):
    """У проекта нет пути (path пуст — NOT NULL колонка, «нет пути» = пустая
    строка, ветка not project.path): файла нет и не быть может — запись
    артефакта есть, в хронике пометка о файле."""
    eng = create_async_engine(_test_url())
    daemon = None
    maker = _maker(eng)
    try:
        _, code = await _ready_task(_test_db)
        await _set_project_path(eng, "")
        agent = await _agent_id(maker)
        from daemon.runner.fake_runner import FakeRunner

        daemon = Daemon(maker, FakeRunner())
        task_id, run_id = await _make_run(eng, code, agent)
        _plant(daemon, run_id, code, agent)
        await _run_log(eng, run_id, 1, "Read run.py")
        await _pause_project(eng, "AH", True)

        requested, stopped = await _run_step(daemon, maker)

        assert requested == 1 and stopped == 1
        ver, body = await _handoff_row(eng, task_id)
        assert ver == 1 and "Составлен демоном" in body, "запись handoff есть без пути проекта"
        chron = await _chronicles(maker, task_id)
        assert any("не записан" in m for m in chron), f"пометки о файле нет: {chron}"
        assert any("нет пути" in m for m in chron), f"пометка «нет пути» в хронике: {chron}"
        run = await _run_row(maker, run_id)
        assert run.outcome == "interrupted" and run.reason_code == "paused"
    finally:
        await _finish(eng, daemon, _maker(_test_db))


# ------------------------------------ НАХОДКА-1 qa_report v2 (cwd СТ п.8)


async def test_force_stop_handoff_cwd_converted_to_container_path(_test_db, tmp_path, monkeypatch):
    """Путь проекта «как на компьютере» (paths.py: в БД хранится хост-путь,
    контейнеры видят файлы под HARNESS_CONTAINER_HOME): cwd составителя
    запасного документа преобразуется host_to_container — та же формула, что
    у файла документа (_document_path) и cwd прогона (run.py). Репозиторий
    доступен ТОЛЬКО по контейнерному пути → git-статус в факте «Состояние
    рабочей копии» настоящий, а не «неизвестно (git недоступен)» — на
    стандартных ~-/Users-путях факт систематически деградировал (сырой
    хост-путь в контейнере не существует)."""
    import subprocess
    from pathlib import Path

    from infrastructure.paths import host_to_container

    host_home = tmp_path / "host-home"  # «контейнерная» домашняя директория
    host_home.mkdir()
    monkeypatch.setenv("HARNESS_HOST_HOME", str(tmp_path))
    monkeypatch.setenv("HARNESS_CONTAINER_HOME", str(host_home))
    # рабочая копия существует ТОЛЬКО по контейнерному пути (как видит её
    # демон): git доступен лишь преобразованному cwd — сырой хост-путь
    # (несуществующий каталог) дал бы «git недоступен»
    host_proj = tmp_path / "proj"
    cont_proj = Path(host_to_container(str(host_proj)))
    assert cont_proj.resolve() == (host_home / "proj").resolve()
    cont_proj.mkdir(parents=True)
    subprocess.run(["git", "init", "-b", "main", str(cont_proj)], check=True, capture_output=True)
    (cont_proj / "draft.py").write_text("x = 1\n", encoding="utf-8")

    eng = create_async_engine(_test_url())
    daemon = None
    maker = _maker(eng)
    try:
        _, code = await _ready_task(_test_db)
        await _set_project_path(eng, str(host_proj))  # хост-путь «как на компьютере»
        agent = await _agent_id(maker)
        from daemon.runner.fake_runner import FakeRunner

        daemon = Daemon(maker, FakeRunner())
        task_id, run_id = await _make_run(eng, code, agent)
        _plant(daemon, run_id, code, agent)
        await _run_log(eng, run_id, 1, "Edit stops.py — правка ветки остановки")
        await _pause_project(eng, "AH", True)

        requested, stopped = await _run_step(daemon, maker)

        assert requested == 1 and stopped == 1
        ver, body = await _handoff_row(eng, task_id)
        assert ver == 1 and "Составлен демоном" in body
        assert "неизвестно (git недоступен)" not in body, (
            f"факт «Состояние рабочей копии» деградировал (cwd — сырой хост-путь): {body}"
        )
        assert "не отслеживаются 1" in body and "draft.py" in body, (
            f"настоящий git-статус не вошёл в документ: {body}"
        )
        doc_path = cont_proj / ".harness" / "handoffs" / f"{code}.md"
        assert doc_path.is_file(), f"файла документа нет по контейнерному пути: {doc_path}"
        assert doc_path.read_text(encoding="utf-8") == body
    finally:
        await _finish(eng, daemon, _maker(_test_db))
