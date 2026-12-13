"""AC-4.7.3.9…13: продолжение сценария удаления проекта (СТ FNR_17 §4.7.3).

Eve-переписка и журнал настроек не тронуты; диск цел; чужие задачи отвязаны
(В-1); откат посреди каскада; НФТ параллельности и экспорта. Помощники —
в test_project_delete_scenario.py (лимит длины файлов 800 строк).
"""

from __future__ import annotations

import asyncio
import datetime
import json
import pathlib
import subprocess
import time
import uuid

import sqlalchemy as sa
from repository.models import (
    ChatMessage,
    Chronicle,
    EveIntent,
    FlowVersion,
    Notification,
    Task,
    TaskRun,
    TaskType,
)
from sqlalchemy import text as sa_text
from usecase.settings import projects as projects_uc

from tests.backend.test_project_delete_scenario import (
    _actor,
    _count,
    _exports_dir,
    _exports_env,
    _finished_run,
    _insert,
    _journal,
    _make_project,
    _make_task,
    _ref,
    _sandbox_project,
    _seed_full,
    _snapshot_counts,
    _task_with_run,
)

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
