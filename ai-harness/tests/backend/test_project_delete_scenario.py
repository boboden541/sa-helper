"""AC-4.7.3.1…AC-4.7.3.13: сценарий удаления проекта (СТ FNR_17 §4.7.3).

Один запрос DELETE делает три шага: остановка агентов (пауза + пометки
project_deleting — остановку и хронику пишет демон 4.3.1), экспорт среза в файл
(22 таблицы §8.2) и каскадное удаление одной транзакцией (отвязка чужих задач
В-1, чистка уведомлений и ключа команд, dead_mnemonic, журнал).

Герметичность остановки — по образцу test_tick_stops.py: живой демон не
участвует: «факт остановки» имитирует помощник теста, проставляющий
stopped_at/finished_at после начала ожидания сценария (риск 8 досье). Предел
ожидания подменяется на 1–6 с для скорости (производственное значение 75
пинится ассертом), экспорт-каталог — monkeypatch.setenv (env читается при
вызове). Уникальные мнемоники DEL*/DF* на тест: проектные строки не мешают
соседям (операционные таблицы трётся фикстурой, БД дропается в конце сессии).
"""

from __future__ import annotations

import asyncio
import datetime
import json
import pathlib
import re
import subprocess
import time
import uuid

import pytest
import sqlalchemy as sa
from repository.models import (
    ChatMessage,
    Chronicle,
    EveIntent,
    FlowVersion,
    Notification,
    Project,
    Task,
    TaskRun,
    TaskType,
    User,
)
from sqlalchemy import text as sa_text
from usecase.settings import projects as projects_uc

_DELETE_REASON = "удаление проекта"
_FOREIGN_MSG = "У проекта есть связи с задачами других проектов — подтвердите их обработку"
_STOP_MSG = (
    "Агенты проекта не остановились за 75 секунд — удаление не выполнено, "
    "проект оставлен на паузе. Повторите позже"
)


# ---------- помощники сценариев (копия test_pause_scenarios.py:23-70) ----------


async def _actor(session):

    return (await session.execute(sa.select(User).where(User.name == "Алексей"))).scalar_one()


async def _sandbox_project(session, mnemonic: str, tmp_path):
    from usecase.settings.projects import ProjectInput, create_project

    project = await create_project(
        session,
        ProjectInput(name=f"Проект {mnemonic}", mnemonic=mnemonic, path=str(tmp_path / mnemonic)),
    )
    await session.commit()
    return await session.get(Project, project.id)


async def _task_with_run(session, actor, mnemonic: str, agent_id=None):
    """Задача проекта + НЕзавершённый прогон (finished_at пуст — ожидание висит)."""
    from repository.models import Task, TaskRun
    from usecase.task.create_task import CreateTaskInput, create_task

    created = await create_task(
        session,
        actor,
        CreateTaskInput(
            project_mnemonic=mnemonic,
            type_key="common_task",
            title=f"Задача-мишень удаления {mnemonic}",
            priority="low",
            author_tag="by_human",
        ),
    )
    task = (await session.execute(sa.select(Task).where(Task.code == created.code))).scalar_one()
    run = TaskRun(task_id=task.id, agent_id=agent_id or actor.id, status_key="in_progress")
    session.add(run)
    await session.commit()
    return task, run


async def _project_row(session, project_id):
    return (
        await session.execute(
            sa.text("SELECT paused, paused_at, paused_by, pause_reason FROM project WHERE id = :i"),
            {"i": project_id},
        )
    ).one()


async def _journal(session, summary_prefix: str) -> dict:
    """Запись журнала настроек по префиксу формулировки (последняя подходящая)."""
    rows = (
        await session.execute(
            sa.text(
                "SELECT j.entity, j.summary, u.name, j.diff FROM settings_journal j "
                'JOIN "user" u ON u.id = j.who_id '
                "WHERE j.summary LIKE :p || '%' ORDER BY j.created_at DESC LIMIT 1"
            ),
            {"p": summary_prefix},
        )
    ).one_or_none()
    assert rows is not None, f"в журнале нет записи на «{summary_prefix}…»"
    return {"entity": rows[0], "summary": rows[1], "who": rows[2], "diff": rows[3]}


# ---------- справочники и фабрики каскада (копия test_project_cascade_delete.py) ----------


async def _ref(session) -> dict:
    row = (
        await session.execute(
            sa_text(
                "SELECT (SELECT id FROM project WHERE mnemonic='AH') AS project, "
                "(SELECT id FROM task_type WHERE key='common_task') AS type, "
                "(SELECT id FROM flow_version WHERE is_current AND is_published LIMIT 1) AS flow, "
                "(SELECT id FROM \"user\" WHERE name='Алексей') AS author"
            )
        )
    ).one()
    return {"project": row.project, "type": row.type, "flow": row.flow, "author": row.author}


async def _make_project(session, mnemonic: str, name: str) -> uuid.UUID:
    return (
        await session.execute(
            sa_text(
                "INSERT INTO project (id, name, mnemonic, path) "
                "VALUES (gen_random_uuid(), :name, :mnemonic, '/tmp') RETURNING id"
            ),
            {"name": name, "mnemonic": mnemonic},
        )
    ).scalar_one()


async def _make_task(
    session, ref: dict, project_id: uuid.UUID, code: str, title: str, story_id: uuid.UUID | None
) -> uuid.UUID:
    return (
        await session.execute(
            sa_text(
                "INSERT INTO task (id, project_id, code, task_type_id, title, description_md, "
                "status_key, flow_version_id, priority, story_id, author_id) "
                "VALUES (gen_random_uuid(), :project, :code, :type, :title, '', 'todo', "
                ":flow, 'medium', :story, :author) RETURNING id"
            ),
            {
                "project": project_id,
                "code": code,
                "type": ref["type"],
                "title": title,
                "flow": ref["flow"],
                "story": story_id,
                "author": ref["author"],
            },
        )
    ).scalar_one()


async def _insert(session, table: str, **values) -> uuid.UUID:
    cols = ", ".join(f'"{c}"' for c in ("id", *values))
    placeholders = ", ".join(("gen_random_uuid()", *(f":{c}" for c in values)))
    stmt = sa_text(f"INSERT INTO {table} ({cols}) VALUES ({placeholders}) RETURNING id")
    return (await session.execute(stmt, values)).scalar_one()


async def _insert_pair(session, table: str, **values) -> None:
    cols = ", ".join(f'"{c}"' for c in values)
    placeholders = ", ".join(f":{c}" for c in values)
    await session.execute(sa_text(f"INSERT INTO {table} ({cols}) VALUES ({placeholders})"), values)


async def _count(session, table: str, where: str, params: dict) -> int:
    return (
        await session.execute(sa_text(f"SELECT count(*) FROM {table} WHERE {where}"), params)
    ).scalar_one()


async def _finished_run(session, ref: dict, task_id: uuid.UUID) -> uuid.UUID:
    """Завершённый прогон: ожидание сценария проходит сразу (демон не нужен)."""
    return await _insert(
        session,
        "task_run",
        task_id=task_id,
        agent_id=ref["author"],
        status_key="in_progress",
        finished_at=datetime.datetime.now(datetime.UTC),
    )


async def _snapshot_counts(session) -> dict:
    """Счётчики операционных таблиц до/после отказа — «данные не изменены»."""
    tables = (
        "project, task, task_run, task_run_log, chronicle, notification, task_relation, "
        "checklist, checklist_item, task_comment, task_artifact, task_branch, app_setting, "
        "dead_mnemonic, psi_document, psi_run, psi_run_item"
    )
    out = {}
    for table in tables.split(", "):
        out[table] = await _count(session, table, "TRUE", {})
    return out


async def _seed_full(session, mnemonic: str, ref: dict) -> dict:
    """Проект «со всем составом §8.2» без межпроектных связей и без активных
    прогонов (удаление проходит сразу). Возвращает id seeded-строк."""
    pid = await _make_project(session, mnemonic, f"Проект {mnemonic}")
    story = await _make_task(session, ref, pid, f"{mnemonic[:4]}-101", "История", None)
    child = await _make_task(session, ref, pid, f"{mnemonic[:4]}-102", "Подзадача", story)
    plain = await _make_task(session, ref, pid, f"{mnemonic[:4]}-103", "Задача", None)

    checklists = {
        kind: await _insert(session, "checklist", task_id=story, kind=kind)
        for kind in ("developer", "psi")
    }
    dev_item = await _insert(
        session,
        "checklist_item",
        checklist_id=checklists["developer"],
        position=1,
        kind="item",
        status="todo",
        text="пункт разработчика",
    )
    psi_item = await _insert(
        session,
        "checklist_item",
        checklist_id=checklists["psi"],
        position=1,
        kind="item",
        status="todo",
        text="пункт ПСИ",
    )
    branch = await _insert(
        session,
        "task_branch",
        task_id=child,
        branch_name=f"task/{mnemonic[:4]}-102",
        worktree_path="/tmp/wt-del",
    )
    doc = await _insert(session, "psi_document", story_id=story, version=1, author_id=ref["author"])
    psi_run = await _insert(
        session, "psi_run", psi_doc_id=doc, run_by=ref["author"], passed=1, failed=0
    )
    run_item = await _insert(
        session,
        "psi_run_item",
        psi_run_id=psi_run,
        item_id=psi_item,
        position=1,
        item_text="пункт ПСИ",
        status="done",
    )
    run = await _finished_run(session, ref, child)
    run_log = await _insert(session, "task_run_log", run_id=run, seq=1, kind="prompt", text="промт")
    payload = await _insert(
        session,
        "chronicle_payload",
        body="промт целиком",
        expires_at=datetime.datetime.now(datetime.UTC) + datetime.timedelta(days=1),
    )
    chronicle = await _insert(
        session,
        "chronicle",
        task_id=child,
        event_type="field",
        author_kind="human",
        message="событие хроники",
        payload_id=payload,
    )
    comment = await _insert(
        session, "task_comment", task_id=story, author_id=ref["author"], body="комментарий"
    )
    tag = await _insert(session, "tag", label=f"tag-{mnemonic.lower()}", is_author=False)
    await _insert_pair(session, "task_tag", task_id=story, tag_id=tag)
    await _insert_pair(session, "task_assignee", task_id=story, user_id=ref["author"])
    artifact = await _insert(
        session,
        "task_artifact",
        task_id=child,
        kind="handoff",
        body_md="передача работы",
        created_by=ref["author"],
    )
    relation = await _insert(
        session, "task_relation", from_task=child, to_task=plain, kind="do_after"
    )
    check = await _insert(
        session,
        "task_check",
        task_id=child,
        batch_id=uuid.uuid4(),
        origin="agent",
        **{"check": "harness_check", "title": "Программная проверка", "passed": True},
    )
    claim = await _insert(
        session,
        "task_claim",
        task_id=child,
        text="ключевое утверждение",
        confidence="observed",
        status="verified",
    )
    unknown = await _insert(
        session,
        "unknown",
        task_id=child,
        question="что не выяснено?",
        question_hash=f"{mnemonic.lower()}-hash",
        severity="low",
        status="open",
    )
    question = await _insert(
        session, "task_question", task_id=child, question="вопрос человеку", kind="question"
    )
    # уведомления: по коду задачи (notifications.py:110) и по мнемонике проекта
    # (ticks.py:396-398, provider_or_path_down)
    note_task = await _insert(
        session,
        "notification",
        code=f"{mnemonic[:4]}-102",
        event_key="blocked",
        message="Задача заблокирована",
    )
    note_mnemonic = await _insert(
        session,
        "notification",
        code=mnemonic,
        event_key="provider_or_path_down",
        message="Провайдер или путь проекта недоступны",
    )
    # ключ разрешённых команд проекта (command_policy._key)
    await session.execute(
        sa_text("INSERT INTO app_setting (key, value) VALUES (:k, '[]')"),
        {"k": f"policy.allowed_commands:{pid}"},
    )
    await session.commit()
    return {
        "pid": pid,
        "story": story,
        "child": child,
        "plain": plain,
        "checklists": checklists,
        "dev_item": dev_item,
        "psi_item": psi_item,
        "branch": branch,
        "doc": doc,
        "psi_run": psi_run,
        "run_item": run_item,
        "run": run,
        "run_log": run_log,
        "payload": payload,
        "chronicle": chronicle,
        "comment": comment,
        "tag": tag,
        "artifact": artifact,
        "relation": relation,
        "check": check,
        "claim": claim,
        "unknown": unknown,
        "question": question,
        "note_task": note_task,
        "note_mnemonic": note_mnemonic,
    }


async def _daemon_closes_run(session, run_id, delay: float = 0.3) -> int:
    """Имитация демона 4.3.1 (риск 8 досье): дожидается пометки сценария
    (демон закрывает только помеченные — stops.py:139-150), затем проставляет
    факт остановки — исход «прерван», код paused, время остановки
    (stops.py:167-193 — stopped_at коммитится вместе с закрытием прогона)."""
    await asyncio.sleep(delay)
    for _ in range(50):  # ≤2.5 с — дальше сценарий и сам сдал бы 503
        marked = (
            await session.execute(
                sa_text("SELECT project_deleting FROM task_run WHERE id = :i"),
                {"i": str(run_id)},
            )
        ).scalar_one_or_none()
        if marked:
            break
        await asyncio.sleep(0.05)
    result = await session.execute(
        sa_text(
            "UPDATE task_run SET stop_requested_at = now(), stopped_at = now(), "
            "finished_at = now(), outcome = 'interrupted', reason_code = 'paused' "
            "WHERE id = :i"
        ),
        {"i": str(run_id)},
    )
    await session.commit()
    return result.rowcount or 0


def _exports_env(monkeypatch, tmp_path) -> pathlib.Path:
    """Каталог экспорта подменяется на тестовый (env читается при вызове)."""
    directory = tmp_path / "exports"
    monkeypatch.setenv("HARNESS_EXPORTS_DIR", str(directory))
    return directory


# ---------- AC-4.7.3.1: без подтверждения / неверная мнемоника — 400 ----------


async def test_ac_4_7_3_1_no_confirm_400(client, session, actor_id, tmp_path):
    actor = await _actor(session)
    dz = await _sandbox_project(session, "DEL1", tmp_path)
    await _task_with_run(session, actor, "DEL1")
    before = await _snapshot_counts(session)

    r = await client.delete(f"/api/v1/projects/{dz.id}")  # тела нет вовсе
    assert r.status_code == 400, r.text
    assert r.json()["message"] == "Для удаления введите мнемонику проекта"
    r = await client.request("DELETE", f"/api/v1/projects/{dz.id}", json={"confirm": ""})
    assert r.status_code == 400, r.text
    assert r.json()["message"] == "Для удаления введите мнемонику проекта"

    after = await _snapshot_counts(session)
    assert after == before, "отказ без подтверждения не меняет данные"


async def test_ac_4_7_3_1_wrong_confirm_400(client, session, actor_id, tmp_path):
    dz = await _sandbox_project(session, "DEL2", tmp_path)
    before = await _snapshot_counts(session)
    r = await client.request("DELETE", f"/api/v1/projects/{dz.id}", json={"confirm": "НЕТО"})
    assert r.status_code == 400, r.text
    assert r.json()["message"] == "Для удаления введите мнемонику проекта"
    after = await _snapshot_counts(session)
    assert after == before
    # регистр не учитывается: мнемоника в нижнем регистре проходит
    r = await client.request(
        "DELETE",
        f"/api/v1/projects/{dz.id}",
        json={"confirm": "del2", "acknowledgeCrossProject": True},
    )
    assert r.status_code == 200, r.text  # регистр не учитывается; признак без связей игнорируется


# ---------- AC-4.7.3.2: межпроектные связи — 409 без отметки, удаляется с ней ----------


async def test_ac_4_7_3_2_cross_project_without_ack_409(client, session, tmp_path):
    ref = await _ref(session)
    dz = await _sandbox_project(session, "DEL3", tmp_path)
    foreign = await _make_project(session, "DF3", "Сосед")
    mine = await _make_task(session, ref, dz.id, "DL3-101", "Моя задача", None)
    other = await _make_task(session, ref, foreign, "DF3-101", "Задача соседа", None)
    await _insert(session, "task_relation", from_task=mine, to_task=other, kind="do_after")
    await session.commit()
    before = await _snapshot_counts(session)

    r = await client.request("DELETE", f"/api/v1/projects/{dz.id}", json={"confirm": "DEL3"})
    assert r.status_code == 409, r.text
    assert r.json()["message"] == _FOREIGN_MSG
    after = await _snapshot_counts(session)
    assert after == before, "отказ 409 не меняет данные"

    r = await client.request(
        "DELETE",
        f"/api/v1/projects/{dz.id}",
        json={"confirm": "DEL3", "acknowledgeCrossProject": True},
    )
    assert r.status_code == 200, r.text


async def test_ac_4_7_3_2_with_ack_deletes(client, session, tmp_path):
    ref = await _ref(session)
    dz = await _sandbox_project(session, "DEL4", tmp_path)
    foreign = await _make_project(session, "DF4", "Сосед")
    mine = await _make_task(session, ref, dz.id, "DL4-101", "Моя задача", None)
    other = await _make_task(session, ref, foreign, "DF4-101", "Задача соседа", None)
    await _insert(session, "task_relation", from_task=other, to_task=mine, kind="blocked_by")
    await session.commit()

    r = await client.request(
        "DELETE",
        f"/api/v1/projects/{dz.id}",
        json={"confirm": "DEL4", "acknowledgeCrossProject": True},
    )
    assert r.status_code == 200, r.text
    assert r.json()["ok"] is True
    # связь унесена каскадом (task_relation CASCADE), чужая задача жива
    assert await _count(session, "task_relation", "id = :i", {"i": mine}) == 0
    assert await _count(session, "task", "id = :i", {"i": other}) == 1


# ---------- AC-4.7.3.3: идущий прогон закрыт «прерван», затем удаление ----------


async def test_ac_4_7_3_3_active_run_stopped_then_deleted(
    client, session, actor_id, tmp_path, monkeypatch
):
    _exports_env(monkeypatch, tmp_path)
    actor = await _actor(session)
    dz = await _sandbox_project(session, "DEL5", tmp_path)
    task, run = await _task_with_run(session, actor, "DEL5")

    response, stopped = await asyncio.gather(
        client.request("DELETE", f"/api/v1/projects/{dz.id}", json={"confirm": "DEL5"}),
        _daemon_closes_run(session, run.id),
    )
    assert stopped == 1, "прогон был жив, когда демон его закрывал — сценарий ждал"
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["ok"] is True
    deleted = data["deleted"]
    assert deleted["mnemonic"] == "DEL5"
    assert deleted["tasks"] == 1 and deleted["runs"] == 1 and deleted["stoppedRuns"] == 1
    assert re.fullmatch(r"DEL5_\d{8}_\d{6}\.json", deleted["exportFile"]), deleted["exportFile"]
    # экспорт-файл на месте
    assert (tmp_path / "exports" / deleted["exportFile"]).is_file()
    # проект удалён
    assert await _count(session, "project", "id = :i", {"i": dz.id}) == 0


# ---------- AC-4.7.3.4/5: демон не работает — 503, повтор при живом демоне ----------


async def test_ac_4_7_3_4_daemon_down_503_project_paused(
    client, session, actor_id, tmp_path, monkeypatch
):
    assert projects_uc.STOP_WAIT_SECONDS == 75, "предел ожидания — 75 с (СТ §4.7.3.2 п.5)"
    monkeypatch.setattr(projects_uc, "STOP_WAIT_SECONDS", 1)  # скорость теста
    _exports_env(monkeypatch, tmp_path)
    actor = await _actor(session)
    dz = await _sandbox_project(session, "DEL6", tmp_path)
    task, run = await _task_with_run(session, actor, "DEL6")

    t0 = time.perf_counter()
    r = await client.request("DELETE", f"/api/v1/projects/{dz.id}", json={"confirm": "DEL6"})
    elapsed = time.perf_counter() - t0
    assert r.status_code == 503, r.text
    assert r.json()["message"] == _STOP_MSG
    assert r.json()["techDetail"] == "runs_without_stop=1"
    assert elapsed <= 76, f"ответ дольше 76 с: {elapsed:.1f} с (НФТ §4.7.3.6 п.1)"

    # проект оставлен на паузе с причиной «удаление проекта», автор — актор запроса
    row = await _project_row(session, dz.id)
    assert row.paused is True
    assert row.paused_at is not None and row.paused_by == actor_id
    assert row.pause_reason == _DELETE_REASON
    # записи на месте: прогон не закрыт сценарием и помечен
    fresh = (
        await session.execute(
            sa_text("SELECT finished_at, outcome, project_deleting FROM task_run WHERE id = :i"),
            {"i": str(run.id)},
        )
    ).one()
    assert fresh.finished_at is None and fresh.outcome is None
    assert fresh.project_deleting is True
    # экспорт не создавался: в каталоге нет файлов
    exports = tmp_path / "exports"
    assert not exports.exists() or not list(exports.glob("*.json"))


async def test_ac_4_7_3_5_repeat_after_503_deletes(
    client, session, actor_id, tmp_path, monkeypatch
):
    monkeypatch.setattr(projects_uc, "STOP_WAIT_SECONDS", 1)
    _exports_env(monkeypatch, tmp_path)
    actor = await _actor(session)
    dz = await _sandbox_project(session, "DEL7", tmp_path)
    task, run = await _task_with_run(session, actor, "DEL7")

    r = await client.request("DELETE", f"/api/v1/projects/{dz.id}", json={"confirm": "DEL7"})
    assert r.status_code == 503, r.text

    # демон «оживает»: закрывает помеченный прогон
    assert await _daemon_closes_run(session, run.id) == 1

    # повторный запрос идемпотентен: пауза/пометки уже стоят — удаление проходит
    r = await client.request("DELETE", f"/api/v1/projects/{dz.id}", json={"confirm": "DEL7"})
    assert r.status_code == 200, r.text
    data = r.json()["deleted"]
    assert data["mnemonic"] == "DEL7" and data["stoppedRuns"] == 1
    assert await _count(session, "project", "id = :i", {"i": dz.id}) == 0
    assert await _count(session, "dead_mnemonic", "mnemonic = :m", {"m": "DEL7"}) == 1


# ---------- AC-4.7.3.6: состав файла экспорта ----------


async def test_ac_4_7_3_6_export_file_contents(client, session, tmp_path, monkeypatch):
    exports = _exports_env(monkeypatch, tmp_path)
    ref = await _ref(session)
    seeded = await _seed_full(session, "DEL8", ref)

    # числа meta.counts обязаны совпасть с предпросмотром (§4.7.3.5)
    preview = (await client.get(f"/api/v1/projects/{seeded['pid']}/delete-preview")).json()

    r = await client.request(
        "DELETE", f"/api/v1/projects/{seeded['pid']}", json={"confirm": "DEL8"}
    )
    assert r.status_code == 200, r.text
    filename = r.json()["deleted"]["exportFile"]

    files = list(exports.glob("*.json"))
    assert [p.name for p in files] == [filename], "один файл, имя из ответа"
    document = json.loads(files[0].read_text(encoding="utf-8"))

    from usecase.settings.project_export import EXPORT_TABLES

    assert set(document) == {"meta", "data"}
    meta = document["meta"]
    assert meta["formatVersion"] == 1
    assert meta["deletedBy"] == "Алексей"
    deleted_at = datetime.datetime.fromisoformat(meta["deletedAt"])
    assert deleted_at.tzinfo is not None, "deletedAt — UTC ISO 8601"
    assert meta["counts"] == preview["counts"], "числа meta = числам предпросмотра"

    # атрибуты строки project до удаления — как в схеме
    assert meta["project"]["mnemonic"] == "DEL8"
    assert meta["project"]["id"] == str(seeded["pid"])

    slices = {s["table"]: s["rows"] for s in document["data"]}
    assert set(slices) == set(EXPORT_TABLES), "по срезу на каждую таблицу §8.2"

    # числа строк в срезах — по seeded-данным
    assert len(slices["project"]) == 1
    assert len(slices["task"]) == 3
    assert len(slices["task_run"]) == 1
    assert len(slices["task_run_log"]) == 1
    assert len(slices["chronicle"]) == 1
    assert len(slices["task_comment"]) == 1
    assert len(slices["task_tag"]) == 1
    assert len(slices["task_assignee"]) == 1
    assert len(slices["task_artifact"]) == 1
    assert len(slices["task_relation"]) == 1
    assert len(slices["task_check"]) == 1
    assert len(slices["task_claim"]) == 1
    assert len(slices["unknown"]) == 1
    assert len(slices["task_question"]) == 1
    assert len(slices["checklist"]) == 2
    assert len(slices["checklist_item"]) == 2
    assert len(slices["task_branch"]) == 1
    assert len(slices["psi_document"]) == 1
    assert len(slices["psi_run"]) == 1
    assert len(slices["psi_run_item"]) == 1
    assert len(slices["notification"]) == 2, "по коду задачи и по мнемонике"
    assert len(slices["app_setting"]) == 1, "ровно ключ policy.allowed_commands:<id>"
    assert slices["app_setting"][0]["key"] == f"policy.allowed_commands:{seeded['pid']}"

    # тяжёлые тексты не экспортируются (риск 3 досье)
    assert all("message" not in row for row in slices["chronicle"])
    assert all("message" in row for row in slices["notification"]), "у уведомлений message остаётся"


# ---------- AC-4.7.3.7: экспорт не записан — 500 без удаления ----------


async def test_ac_4_7_3_7_export_failed_500_no_delete(client, session, tmp_path, monkeypatch):
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("файл вместо каталога", encoding="utf-8")
    monkeypatch.setenv("HARNESS_EXPORTS_DIR", str(blocker))
    ref = await _ref(session)
    seeded = await _seed_full(session, "DEL9", ref)

    r = await client.request(
        "DELETE", f"/api/v1/projects/{seeded['pid']}", json={"confirm": "DEL9"}
    )
    assert r.status_code == 500, r.text
    assert r.json()["message"] == "Не удалось сохранить экспорт — удаление отменено"

    # проект и записи на месте; проект на паузе «удаление проекта»
    assert await _count(session, "project", "id = :i", {"i": seeded["pid"]}) == 1
    assert await _count(session, "task", "id = :i", {"i": seeded["child"]}) == 1
    assert await _count(session, "task_run", "id = :i", {"i": seeded["run"]}) == 1
    assert await _count(session, "notification", "id = :i", {"i": seeded["note_task"]}) == 1
    row = await _project_row(session, seeded["pid"])
    assert row.paused is True and row.pause_reason == _DELETE_REASON
    assert await _count(session, "dead_mnemonic", "mnemonic = :m", {"m": "DEL9"}) == 0


# ---------- AC-4.7.3.8: после удаления не остаётся ничего, мнемоника запрещена ----------


async def test_ac_4_7_3_8_no_leftovers_mnemonic_dead(client, session, tmp_path, monkeypatch):
    _exports_env(monkeypatch, tmp_path)
    ref = await _ref(session)
    seeded = await _seed_full(session, "DEL10", ref)

    r = await client.request(
        "DELETE", f"/api/v1/projects/{seeded['pid']}", json={"confirm": "DEL10"}
    )
    assert r.status_code == 200, r.text

    for table, row_id in [
        ("project", seeded["pid"]),
        ("task", seeded["story"]),
        ("task", seeded["child"]),
        ("task", seeded["plain"]),
        ("task_branch", seeded["branch"]),
        ("psi_document", seeded["doc"]),
        ("psi_run", seeded["psi_run"]),
        ("psi_run_item", seeded["run_item"]),
        ("task_run", seeded["run"]),
        ("task_run_log", seeded["run_log"]),
        ("chronicle", seeded["chronicle"]),
        ("task_comment", seeded["comment"]),
        ("task_artifact", seeded["artifact"]),
        ("task_relation", seeded["relation"]),
        ("task_check", seeded["check"]),
        ("task_claim", seeded["claim"]),
        ("unknown", seeded["unknown"]),
        ("task_question", seeded["question"]),
        ("notification", seeded["note_task"]),
        ("notification", seeded["note_mnemonic"]),
        *[("checklist", cl_id) for cl_id in seeded["checklists"].values()],
        ("checklist_item", seeded["dev_item"]),
        ("checklist_item", seeded["psi_item"]),
    ]:
        assert await _count(session, table, "id = :i", {"i": row_id}) == 0, (
            f"{table} {row_id} пережил удаление проекта"
        )
    assert await _count(session, "task_tag", "task_id = :i", {"i": seeded["story"]}) == 0
    assert await _count(session, "task_assignee", "task_id = :i", {"i": seeded["story"]}) == 0
    key = f"policy.allowed_commands:{seeded['pid']}"
    assert await _count(session, "app_setting", "key = :k", {"k": key}) == 0, (
        "ключ разрешённых команд удалён"
    )
    # мнемоника запрещена (AC-4.7.3.8) и не переиспользуется
    assert await _count(session, "dead_mnemonic", "mnemonic = :m", {"m": "DEL10"}) == 1
    with pytest.raises(Exception, match="не переиспользуется"):
        from usecase.settings.projects import ProjectInput, create_project

        await create_project(
            session, ProjectInput(name="Дубль", mnemonic="DEL10", path=str(tmp_path / "d10"))
        )
    # метка общесистемная — живёт (§8.2 «что остаётся»)
    assert await _count(session, "tag", "id = :i", {"i": seeded["tag"]}) == 1


# ---------- AC-4.7.3.9: Eve-переписка и журнал настроек не тронуты ----------


async def test_ac_4_7_3_9_eve_and_journal_intact(client, session, actor_id, tmp_path, monkeypatch):
    _exports_env(monkeypatch, tmp_path)
    ref = await _ref(session)
    seeded = await _seed_full(session, "DEL11", ref)
    chat = ChatMessage(user_id=actor_id, role="user", body="запрос Eve к проекту", task_code=None)
    session.add(chat)
    await session.flush()
    intent = EveIntent(
        user_id=actor_id, payload={"action": "noop"}, expires_at=datetime.datetime.now(datetime.UTC)
    )
    session.add(intent)
    await session.flush()
    await session.execute(
        sa_text(
            "INSERT INTO settings_journal (id, who_id, entity, summary, diff) "
            "VALUES (gen_random_uuid(), :w, 'project', 'Проект DEL11 правка пути', '[]')"
        ),
        {"w": str(actor_id)},
    )
    await session.commit()

    r = await client.request(
        "DELETE", f"/api/v1/projects/{seeded['pid']}", json={"confirm": "DEL11"}
    )
    assert r.status_code == 200, r.text
    filename = r.json()["deleted"]["exportFile"]

    # переписка и намерения Eve остались (в БД), хроники удалённого проекта — ушли
    assert await _count(session, "chat_message", "id = :i", {"i": chat.id}) == 1
    assert await _count(session, "eve_intent", "user_id = :i", {"i": actor_id}) == 1
    # прежняя запись журнала на месте + новая запись об удалении
    old_entry = await _journal(session, "Проект DEL11 правка пути")
    assert old_entry["who"] == "Алексей"
    entry = await _journal(session, "Проект DEL11 удалён")
    assert entry["entity"] == "project"
    assert entry["who"] == "Алексей", "автор — актор запроса"
    assert filename in entry["summary"], "в журнале имя файла экспорта"
    assert entry["summary"].startswith("Проект DEL11 удалён: задач"), (
        f"формулировка канона: {entry['summary']}"
    )


# ---------- AC-4.7.3.10: папка, ветки и файлы handoff на диске целы ----------


async def test_ac_4_7_3_10_disk_untouched(client, session, tmp_path, monkeypatch):
    _exports_env(monkeypatch, tmp_path)
    ref = await _ref(session)
    dz = await _sandbox_project(session, "DEL12", tmp_path)
    task_id = await _make_task(session, ref, dz.id, "DL12-101", "Задача с веткой", None)
    await _insert(
        session,
        "task_branch",
        task_id=task_id,
        branch_name="task/DL12-101",
        worktree_path=str(tmp_path / "wt-dl12"),
    )
    await _finished_run(session, ref, task_id)
    # git-ветка задачи и файлы handoff на диске
    branching = subprocess.run(["git", "branch", "task/DL12-101"], cwd=dz.path, capture_output=True)
    assert branching.returncode == 0
    handoffs = pathlib.Path(dz.path) / ".harness" / "handoffs"
    handoffs.mkdir(parents=True, exist_ok=True)
    handoff = handoffs / "DL12-101.md"
    handoff.write_text("передача работы", encoding="utf-8")
    marker = pathlib.Path(dz.path) / "src.py"
    marker.write_text("код проекта", encoding="utf-8")
    await session.commit()

    r = await client.request("DELETE", f"/api/v1/projects/{dz.id}", json={"confirm": "DEL12"})
    assert r.status_code == 200, r.text

    # строка ветки ушла каскадом, диск не тронут (§4.7.3.2 п.11)
    assert await _count(session, "task_branch", "task_id = :i", {"i": task_id}) == 0
    assert pathlib.Path(dz.path).is_dir(), "папка проекта на диске"
    assert (
        subprocess.run(
            ["git", "rev-parse", "--verify", "task/DL12-101"], cwd=dz.path, capture_output=True
        ).returncode
        == 0
    ), "ветка task/<код> на диске цела"
    assert handoff.read_text(encoding="utf-8") == "передача работы"
    assert marker.read_text(encoding="utf-8") == "код проекта"


# ---------- AC-4.7.3.11: чужие задачи отвязаны с записью в их хронике ----------


async def test_ac_4_7_3_11_foreign_tasks_unlinked_with_chronicle(
    client, session, tmp_path, monkeypatch
):
    _exports_env(monkeypatch, tmp_path)
    ref = await _ref(session)
    dz = await _sandbox_project(session, "DEL13", tmp_path)
    foreign = await _make_project(session, "DF13", "Сосед")
    story = await _make_task(session, ref, dz.id, "DL13-101", "История", None)
    own_child = await _make_task(session, ref, dz.id, "DL13-102", "Свой ребёнок", story)
    foreign_child = await _make_task(
        session, ref, foreign, "DF13-101", "Чужая подзадача в истории", story
    )
    await session.commit()

    r = await client.request(
        "DELETE",
        f"/api/v1/projects/{dz.id}",
        json={"confirm": "DEL13", "acknowledgeCrossProject": True},
    )
    assert r.status_code == 200, r.text

    # чужая задача осталась и отвязана, своя ушла каскадом
    assert await _count(session, "task", "id = :i", {"i": foreign_child}) == 1
    assert await _count(session, "task", "id = :i", {"i": story}) == 0
    assert await _count(session, "task", "id = :i", {"i": own_child}) == 0
    row = (
        await session.execute(
            sa_text("SELECT project_id, story_id FROM task WHERE id = :i"), {"i": foreign_child}
        )
    ).one()
    assert row.project_id == foreign and row.story_id is None, "story_id очищен (решение В-1)"
    # запись в хронике отвязанной задачи
    notes = (
        await session.execute(
            sa_text(
                "SELECT message FROM chronicle WHERE task_id = :t AND author_kind = 'auto' "
                "AND rule_code = 'project_deleted'"
            ),
            {"t": str(foreign_child)},
        )
    ).all()
    assert len(notes) == 1, "в хронике отвязанной задачи — запись об отвязке"
    assert "DEL13" in notes[0].message


# ---------- AC-4.7.3.12: ошибка посреди каскада — откат, 500 ----------


async def test_ac_4_7_3_12_midway_error_rollback(client, session, tmp_path, monkeypatch):
    _exports_env(monkeypatch, tmp_path)
    ref = await _ref(session)
    seeded = await _seed_full(session, "DEL14", ref)

    async def _boom(session, project_id):
        raise RuntimeError("взрыв посреди шага 4")

    monkeypatch.setattr(projects_uc, "_delete_project_command_key", _boom)
    before = await _snapshot_counts(session)

    r = await client.request(
        "DELETE", f"/api/v1/projects/{seeded['pid']}", json={"confirm": "DEL14"}
    )
    assert r.status_code == 500, r.text
    assert "Не удалось" in r.json()["message"]

    # транзакция откатилась: проект/задачи/уведомления/ключ команд на месте
    after = await _snapshot_counts(session)
    assert after == before, "ошибка посреди шага 4 откатывает транзакцию"
    assert await _count(session, "project", "id = :i", {"i": seeded["pid"]}) == 1
    assert await _count(session, "task", "id = :i", {"i": seeded["child"]}) == 1
    assert await _count(session, "notification", "id = :i", {"i": seeded["note_task"]}) == 1
    assert (
        await _count(
            session, "app_setting", "key = :k", {"k": f"policy.allowed_commands:{seeded['pid']}"}
        )
        == 1
    )
    # dead_mnemonic без мнемоники (шаг 4e не дожил до фиксации)
    assert await _count(session, "dead_mnemonic", "mnemonic = :m", {"m": "DEL14"}) == 0


# ---------- AC-4.7.3.13: НФТ — параллельный запрос, время и размер ----------


async def test_ac_4_7_3_13_parallel_request_not_blocked(
    client, session, actor_id, tmp_path, monkeypatch
):
    monkeypatch.setattr(projects_uc, "STOP_WAIT_SECONDS", 6)
    _exports_env(monkeypatch, tmp_path)
    actor = await _actor(session)
    dz = await _sandbox_project(session, "DEL15", tmp_path)
    await _task_with_run(session, actor, "DEL15")  # никто не остановит — ждём до 503

    deletion = asyncio.create_task(
        client.request("DELETE", f"/api/v1/projects/{dz.id}", json={"confirm": "DEL15"})
    )
    await asyncio.sleep(1.0)  # сценарий уже в ожидании остановки
    t0 = time.perf_counter()
    status = await client.get("/api/v1/pipeline-status")
    parallel = time.perf_counter() - t0
    assert status.status_code == 200, status.text
    assert parallel <= 2.0, f"параллельный запрос дольше 2 с: {parallel:.2f} с (НФТ §4.7.3.6 п.2)"

    r = await deletion
    assert r.status_code == 503, "демона нет — ожидание кончается 503"


async def test_ac_4_7_3_13_export_time_and_size(client, session, actor_id, tmp_path, monkeypatch):
    """~12 000 связных строк (2000 задач + 6000 хроника + 4000 прогона + 2000
    уведомлений): экспорт+удаление ≤ 60 с, файл ≤ 50 МБ (НФТ §4.7.3.6 п.3–4)."""
    exports = _exports_env(monkeypatch, tmp_path)
    actor_id_ = actor_id
    dz = await _sandbox_project(session, "DEL16", tmp_path)
    type_id, flow_version_id = (
        await session.execute(
            sa.select(TaskType.id, FlowVersion.id)
            .join(
                FlowVersion,
                sa.and_(
                    FlowVersion.task_type_id == TaskType.id,
                    FlowVersion.is_current.is_(True),
                    FlowVersion.is_published.is_(True),
                ),
            )
            .where(TaskType.key == "common_task")
            .order_by(FlowVersion.version.desc())
            .limit(1)
        )
    ).one()

    n_tasks = 2000
    task_rows = [
        {
            "id": uuid.uuid4(),
            "project_id": dz.id,
            "code": f"BT{i:05d}",
            "task_type_id": type_id,
            "title": f"Массовая задача {i}",
            "description_md": "",
            "status_key": "todo",
            "flow_version_id": flow_version_id,
            "priority": "medium",
            "story_id": None,
            "author_id": actor_id_,
        }
        for i in range(n_tasks)
    ]
    await session.execute(sa.insert(Task), task_rows)
    finished = datetime.datetime.now(datetime.UTC)
    await session.execute(
        sa.insert(TaskRun),
        [
            {
                "id": uuid.uuid4(),
                "task_id": row["id"],
                "agent_id": actor_id_,
                "status_key": "run",
                "attempt_no": attempt,
                "finished_at": finished,
            }
            for row in task_rows
            for attempt in (1, 2)
        ],
    )
    await session.execute(
        sa.insert(Chronicle),
        [
            {
                "id": uuid.uuid4(),
                "task_id": row["id"],
                "event_type": "agent",
                "author_kind": "agent",
                "message": f"строка хроники {j}",
            }
            for row in task_rows
            for j in range(3)
        ],
    )
    await session.execute(
        sa.insert(Notification),
        [
            {
                "id": uuid.uuid4(),
                "code": row["code"],
                "event_key": "blocked",
                "message": f"Задача {row['code']} заблокирована",
            }
            for row in task_rows
        ],
    )
    await session.commit()

    t0 = time.perf_counter()
    r = await client.request("DELETE", f"/api/v1/projects/{dz.id}", json={"confirm": "DEL16"})
    elapsed = time.perf_counter() - t0
    assert r.status_code == 200, r.text
    assert elapsed <= 60, f"экспорт+удаление дольше 60 с: {elapsed:.1f} с (НФТ §4.7.3.6 п.3)"

    file = exports / r.json()["deleted"]["exportFile"]
    size = file.stat().st_size
    assert size <= 50 * 1024 * 1024, f"файл экспорта больше 50 МБ: {size} (НФТ §4.7.3.6 п.4)"
    document = json.loads(file.read_text(encoding="utf-8"))
    rows_by_table = {s["table"]: s["rows"] for s in document["data"]}
    assert len(rows_by_table["task"]) == n_tasks
    assert len(rows_by_table["task_run"]) == 2 * n_tasks
    assert len(rows_by_table["chronicle"]) == 3 * n_tasks
    assert len(rows_by_table["notification"]) == n_tasks
    # база после удаления пуста от проекта
    assert await _count(session, "task", "project_id = :p", {"p": str(dz.id)}) == 0
