"""AC-4.6.1.1…AC-4.6.1.6: Eve — сценарий паузы и снимок проектов (СТ FNR_17 §4.6.1).

Подтверждённое намерение pipeline_pause вызывает ТЕ ЖЕ сценарии, что рубильники
интерфейса (4.5.1): без проекта — глобальная pipeline_uc.pause, с проектом —
projects_uc.set_paused; прямой записи AppSetting в ветке подтверждения больше
нет, прогоны не закрываются (остановку делает демон 4.3.x), автор журнала —
подтвердивший «да». Снимок состояния Eve — инструмент projects_status (агент-режим)
и _system_context (фолбэк) — собирается из коллектора 4.5.2
(usecase.settings.pipeline.status): паузы проектов, состояния пути, останавливающиеся
прогоны, живость демона — только база.

Намерение проверяется без SDK-агента: save_intent + handle_message(..., "да")
(образец test_journal_stage5.py:197-215); регистрация propose_action —
модуль-уровневая propose_intent (замыкание _build_tools требует claude_agent_sdk).

app_setting и project не входят в TRUNCATE фикстуры — тесты чистят ключи демона
сами (образец test_pause_scenarios.py) и используют свои мнемоники проектов
(таблица project накапливается в рамках сессии тестов).
"""

from __future__ import annotations

import datetime as dt

import sqlalchemy as sa

GLOBAL_REASON = "Плановое обслуживание через Eve"
PROJECT_REASON = "Заморозка ветки через Eve"

# ключи демона в app_setting (читает коллектор 4.5.2); не в TRUNCATE — чистим сами
KEY_PAUSED = "daemon.paused"
KEY_HEARTBEAT = "daemon:heartbeat"
KEY_GRACE = "daemon.stop_grace_seconds"


# ---------- помощники (образцы: test_pause_scenarios.py, test_pipeline_status.py) ----------


async def _actor(session):
    from repository.models import User

    return (await session.execute(sa.select(User).where(User.name == "Алексей"))).scalar_one()


async def _sandbox_project(session, mnemonic: str, tmp_path):
    from repository.models import Project
    from usecase.settings.projects import ProjectInput, create_project

    project = await create_project(
        session,
        ProjectInput(name=f"Проект {mnemonic}", mnemonic=mnemonic, path=str(tmp_path / mnemonic)),
    )
    await session.commit()
    return await session.get(Project, project.id)


async def _task_with_run(session, actor, mnemonic: str, agent_id=None):
    """Задача проекта + незавершённый прогон (finished_at пуст — образец GR досье §5)."""
    from repository.models import Task, TaskRun
    from usecase.task.create_task import CreateTaskInput, create_task

    created = await create_task(
        session,
        actor,
        CreateTaskInput(
            project_mnemonic=mnemonic,
            type_key="common_task",
            title=f"Задача-мишень Eve-паузы {mnemonic}",
            priority="low",
            author_tag="by_human",
        ),
    )
    task = (await session.execute(sa.select(Task).where(Task.code == created.code))).scalar_one()
    run = TaskRun(task_id=task.id, agent_id=agent_id or actor.id, status_key="in_progress")
    session.add(run)
    await session.commit()
    return task, run


async def _set_daemon_keys(session, **values: str | None) -> None:
    """app_setting не в TRUNCATE — ставим/чистим ключи демона сами (герметичность).

    Имена аргументов — сами ключи: daemon.paused / daemon:heartbeat / daemon.stop_grace_seconds.
    """
    for key, value in values.items():
        if value is None:
            await session.execute(sa.text("DELETE FROM app_setting WHERE key = :k"), {"k": key})
        else:
            await session.execute(
                sa.text(
                    "INSERT INTO app_setting (key, value) VALUES (:k, :v) "
                    "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value"
                ),
                {"k": key, "v": value},
            )
    await session.commit()


async def _clear_daemon_keys(session) -> None:
    await _set_daemon_keys(session, **{KEY_PAUSED: None, KEY_HEARTBEAT: None, KEY_GRACE: None})


async def _pulse(seconds_ago: float) -> str:
    """Наивная UTC ISO-строка — формат пульса демона (to_char 'YYYY-MM-DD"T"HH24:MI:SS.US')."""
    moment = dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=seconds_ago)
    return moment.strftime("%Y-%m-%dT%H:%M:%S.%f")


async def _flag(session) -> str | None:
    return (
        await session.execute(
            sa.text("SELECT value FROM app_setting WHERE key = :k"), {"k": KEY_PAUSED}
        )
    ).scalar_one_or_none()


async def _journal_count(session, summary_prefix: str) -> int:
    return (
        await session.execute(
            sa.text("SELECT count(*) FROM settings_journal WHERE summary LIKE :p || '%'"),
            {"p": summary_prefix},
        )
    ).scalar_one()


async def _journal(session, summary_prefix: str) -> dict:
    """Запись журнала настроек по префиксу формулировки (последняя подходящая)."""
    rows = (
        await session.execute(
            sa.text(
                "SELECT j.entity, j.summary, u.name FROM settings_journal j "
                'JOIN "user" u ON u.id = j.who_id '
                "WHERE j.summary LIKE :p || '%' ORDER BY j.created_at DESC LIMIT 1"
            ),
            {"p": summary_prefix},
        )
    ).one_or_none()
    assert rows is not None, f"в журнале нет записи на «{summary_prefix}…»"
    return {"entity": rows[0], "summary": rows[1], "who": rows[2]}


async def _save_and_confirm(session, actor, intent: dict) -> dict:
    """Намерение → «да» без SDK (образец test_journal_stage5.py:206-211)."""
    from usecase.assistant.eve import handle_message
    from usecase.assistant.eve_intents import save_intent

    await save_intent(session, actor.id, intent)
    await session.commit()
    return await handle_message(session, actor, "да")


# ---------- AC-4.6.1.1: глобальная пауза — через сценарий, журнал с автором ----------


async def test_ac_4_6_1_1_global_pause_via_scenario_journal_author(session, actor_id, tmp_path):
    await _clear_daemon_keys(session)
    actor = await _actor(session)
    await _sandbox_project(session, "VA", tmp_path)
    task, run = await _task_with_run(session, actor, "VA")
    # резерв выставлен до паузы — ветка Eve не должна его снимать (СТ §4.5.1.2.2)
    task.reserved_by = actor.id
    task.reserved_at = sa.func.now()
    session.add(task)
    await session.commit()

    reply = await _save_and_confirm(
        session, actor, {"kind": "pipeline_pause", "paused": True, "reason": GLOBAL_REASON}
    )

    # флаг стоит — но записан сценарием, не прямым upsert ветки
    assert await _flag(session) == "true"
    # журнал с автором — подтвердивший «да» (СТ §4.6.1: автор записи журнала — человек)
    entry = await _journal(session, "Конвейер приостановлен")
    assert entry["entity"] == "flow"
    assert entry["summary"] == f"Конвейер приостановлен: {GLOBAL_REASON}"
    assert entry["who"] == "Алексей"
    # прогоны НЕ закрыты (остановку делает демон 4.3.x), исход не выставлен
    fresh = (
        await session.execute(
            sa.text("SELECT finished_at, outcome FROM task_run WHERE id = :i"), {"i": run.id}
        )
    ).one()
    assert fresh.finished_at is None, "ветка Eve не закрывает прогоны"
    assert fresh.outcome is None
    reserved = (
        await session.execute(sa.text("SELECT reserved_by FROM task WHERE id = :i"), {"i": task.id})
    ).scalar_one()
    assert str(reserved) == str(actor.id), "ветка Eve не снимает резерв задачи"
    # аудит: ответ Eve записан в chat_message (досье §7 — разрыва аудита нет)
    audited = (
        await session.execute(
            sa.text(
                "SELECT count(*) FROM chat_message WHERE role = 'assistant' "
                "AND body LIKE 'Конвейер приостановлен%'"
            )
        )
    ).scalar_one()
    assert audited >= 1
    assert "1" in reply["reply"] and "мин" in reply["reply"]
    await _clear_daemon_keys(session)


# ---------- AC-4.6.1.2: пауза по проекту — только цель, глобальный флаг не тронут ----------


async def test_ac_4_6_1_2_project_pause_only_target(session, actor_id, tmp_path):
    await _clear_daemon_keys(session)
    actor = await _actor(session)
    target = await _sandbox_project(session, "VB", tmp_path)
    other = await _sandbox_project(session, "VC", tmp_path)
    await _task_with_run(session, actor, "VB")
    await _task_with_run(session, actor, "VC")

    reply = await _save_and_confirm(
        session,
        actor,
        {"kind": "pipeline_pause", "paused": True, "project": "vb", "reason": PROJECT_REASON},
    )

    assert reply["reply"].startswith("Проект VB"), "мнемоника нормализуется .upper()"
    row = (
        await session.execute(
            sa.text("SELECT paused, paused_at, paused_by, pause_reason FROM project WHERE id = :i"),
            {"i": target.id},
        )
    ).one()
    assert row.paused is True
    assert row.paused_at is not None
    assert str(row.paused_by) == str(actor_id), "автор паузы — подтвердивший «да»"
    assert row.pause_reason == PROJECT_REASON
    # остальные проекты и глобальный флаг не тронуты (AC-4.6.1.2)
    other_row = (
        await session.execute(
            sa.text("SELECT paused, paused_at, paused_by, pause_reason FROM project WHERE id = :i"),
            {"i": other.id},
        )
    ).one()
    assert other_row.paused is False and other_row.paused_at is None
    assert other_row.paused_by is None and other_row.pause_reason is None
    assert await _flag(session) is None, "глобальный флаг не ставится при проектной паузе"
    entry = await _journal(session, "Проект VB приостановлен")
    assert entry["entity"] == "project"
    assert entry["who"] == "Алексей"
    # уборка: таблица project не траницуется фикстурой — снимаем паузу цели,
    # чтобы накопленное состояние не утекло в тесты снимка 4.6.1.4
    from usecase.settings import projects as projects_uc

    await projects_uc.set_paused(session, target.id, actor_id, paused=False, reason=None)


# ---------- AC-4.6.1.3: несуществующая мнемоника — намерение не записывается ----------


async def test_ac_4_6_1_3_unknown_mnemonic_no_intent(session, actor_id, tmp_path):
    await _clear_daemon_keys(session)
    actor = await _actor(session)
    await _sandbox_project(session, "TEST", tmp_path)
    from usecase.assistant import eve_agent

    # (а) регистрация propose_action: неизвестная мнемоника — до register_intent
    registered: list[dict] = []
    result = await eve_agent.propose_intent(
        {"kind": "pipeline_pause", "project": "NOPE"}, registered.append
    )
    assert result["content"][0]["text"] == "Проект NOPE не найден"
    assert registered == [], "намерение с несуществующим проектом не записывается"

    # существующая мнемоника — записывается, нормализована .upper()
    result = await eve_agent.propose_intent(
        {"kind": "pipeline_pause", "project": "test", "paused": True, "reason": "r"},
        registered.append,
    )
    assert "Намерение записано" in result["content"][0]["text"]
    assert len(registered) == 1 and registered[0]["project"] == "TEST"

    # помощник проверки — модуль-уровень, тестируемо без SDK (досье §5.2)
    assert await eve_agent.unknown_project_reply(session, "nope") == "Проект NOPE не найден"
    assert await eve_agent.unknown_project_reply(session, "TEST") is None
    assert await eve_agent.unknown_project_reply(session, None) is None

    # (б) ветка подтверждения: проект исчез между регистрацией и «да» — сценарий не зовётся
    journal_before = await _journal_count(session, "Конвейер приостановлен")
    reply = await _save_and_confirm(
        session, actor, {"kind": "pipeline_pause", "paused": True, "project": "NOPE"}
    )
    assert reply["reply"] == "Проект NOPE не найден"
    assert await _flag(session) is None, "флаг не ставится по несуществующему проекту"
    eve_intent_left = (
        await session.execute(sa.text("SELECT count(*) FROM eve_intent"))
    ).scalar_one()
    assert eve_intent_left == 0, "намерение израсходовано, нового не осталось"
    assert await _journal_count(session, "Конвейер приостановлен") == journal_before, (
        "журнал настроек не пишется по несуществующему проекту"
    )


# ---------- AC-4.6.1.4: снимок — паузы, пути, остановка, живость (источник 4.5.2) ----------


async def test_ac_4_6_1_4_snapshot_pauses_paths_stopping_alive(session, actor_id, tmp_path):
    await _clear_daemon_keys(session)
    actor = await _actor(session)
    paused_project = await _sandbox_project(session, "VD", tmp_path)
    await _sandbox_project(session, "VE", tmp_path)
    _, _ = await _task_with_run(session, actor, "VD")
    _, stopping_run = await _task_with_run(session, actor, "VE")
    from usecase.settings import projects as projects_uc

    # пауза проекта — сценарием 4.5.1 (его же вызовет и Eve)
    await projects_uc.set_paused(
        session, paused_project.id, actor_id, paused=True, reason=PROJECT_REASON
    )
    # состояние пути пишет демон 4.2.1 — имитируем сохранённое значение
    await session.execute(
        sa.text(
            "UPDATE project SET path_status = 'missing', path_detail = 'нет каталога', "
            "path_checked_at = now() WHERE id = :i"
        ),
        {"i": paused_project.id},
    )
    # запрос на остановку прогона (демон 4.3.1)
    await session.execute(
        sa.text("UPDATE task_run SET stop_requested_at = now() WHERE id = :i"),
        {"i": stopping_run.id},
    )
    await _set_daemon_keys(session, **{KEY_PAUSED: "true", KEY_HEARTBEAT: await _pulse(10)})
    await session.commit()

    from usecase.assistant import eve_agent

    # агент-режим: снимок инструмента projects_status — один источник 4.5.2
    snap = await eve_agent.projects_snapshot(session)
    assert snap["paused"] is True
    assert snap["daemonAlive"] is True
    assert snap["stoppingRuns"] == 1
    # таблица project не траницуется — паузы чужих тестов копятся, поэтому
    # счётчик проверяется инвариантом коллектора, а не абсолютным числом
    assert snap["pausedProjects"] == sum(1 for p in snap["projects"] if p["paused"])
    assert snap["stopGraceSeconds"] == 180, "дефолт срока ожидания из 4.5.2"
    by_mnemonic = {p["mnemonic"]: p for p in snap["projects"]}
    assert by_mnemonic["VD"]["paused"] is True
    assert by_mnemonic["VD"]["pathStatus"] == "missing"
    assert by_mnemonic["VD"]["stopping"] is False
    assert by_mnemonic["VE"]["paused"] is False
    assert by_mnemonic["VE"]["stopping"] is True

    # фолбэк-режим: _system_context — тот же источник (СТ §4.6.1)
    from usecase.assistant.eve import _system_context

    context = await _system_context(session)
    assert "VD" in context and "на паузе" in context, context
    assert "missing" in context, "состояние пути в контексте Eve"
    assert "VE" in context and "останавливается" in context, context
    assert "демон" in context, "живость демона в контексте Eve"
    await _clear_daemon_keys(session)


# ---------- AC-4.6.1.5: ответ называет число прогонов и срок в минутах ----------


async def test_ac_4_6_1_5_reply_runs_count_wait_minutes(session, actor_id, tmp_path):
    await _clear_daemon_keys(session)
    actor = await _actor(session)
    await _sandbox_project(session, "VF", tmp_path)
    await _task_with_run(session, actor, "VF")
    await _task_with_run(session, actor, "VF")  # два не-чат прогона

    reply = await _save_and_confirm(session, actor, {"kind": "pipeline_pause", "paused": True})
    assert "2" in reply["reply"], "число останавливаемых прогонов в ответе"
    assert "3 мин" in reply["reply"], "дефолт 180 с → ceil = 3 мин"
    await _clear_daemon_keys(session)

    # срок ожидания читается из daemon.stop_grace_seconds (ceil до минуты)
    await _set_daemon_keys(session, **{KEY_GRACE: "45"})
    reply = await _save_and_confirm(session, actor, {"kind": "pipeline_pause", "paused": True})
    assert "1 мин" in reply["reply"], "ceil(45/60) = 1 мин"
    await _clear_daemon_keys(session)


# ---------- AC-4.6.1.6: снятие обоих видов — через те же сценарии ----------


async def test_ac_4_6_1_6_resume_both_kinds_clear_fields(session, actor_id, tmp_path):
    await _clear_daemon_keys(session)
    actor = await _actor(session)
    project = await _sandbox_project(session, "VG", tmp_path)
    await _task_with_run(session, actor, "VG")

    # глобальная: пауза → снятие
    await _save_and_confirm(session, actor, {"kind": "pipeline_pause", "paused": True})
    assert await _flag(session) == "true"
    resumed = await _save_and_confirm(session, actor, {"kind": "pipeline_pause", "paused": False})
    assert await _flag(session) == "false", "снятие вызывает тот же сценарий (paused=False)"
    assert "возобновлён" in resumed["reply"]
    assert "прогонов" not in resumed["reply"], "при снятии счётчик не называется (stopRequested=0)"
    await _clear_daemon_keys(session)

    # проектная: пауза → снятие, все 4 поля очищены (ck_project_pause_state)
    await _save_and_confirm(
        session,
        actor,
        {"kind": "pipeline_pause", "paused": True, "project": "VG", "reason": PROJECT_REASON},
    )
    row = (
        await session.execute(
            sa.text("SELECT paused, paused_at, paused_by, pause_reason FROM project WHERE id = :i"),
            {"i": project.id},
        )
    ).one()
    assert row.paused is True and row.paused_at is not None
    reply = await _save_and_confirm(
        session, actor, {"kind": "pipeline_pause", "paused": False, "project": "VG"}
    )
    row = (
        await session.execute(
            sa.text("SELECT paused, paused_at, paused_by, pause_reason FROM project WHERE id = :i"),
            {"i": project.id},
        )
    ).one()
    assert row.paused is False
    assert row.paused_at is None and row.paused_by is None and row.pause_reason is None, (
        "снятие очищает время/автора/причину согласованно"
    )
    assert "возобновлён" in reply["reply"]
    entry = await _journal(session, "Проект VG возобновлён")
    assert entry["entity"] == "project"
    assert entry["who"] == "Алексей"
    await _clear_daemon_keys(session)
