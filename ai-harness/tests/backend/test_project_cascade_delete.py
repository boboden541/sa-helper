"""AC-4.7.1.1…AC-4.7.1.4: каскадное удаление проекта и ссылки из других проектов
(СТ FNR_17 §4.7.1, состав каскада — §8.2, решение В-1 — защитная сетка по story_id).

Каскад проверяется поведением на живой схеме тестовой БД (фикстура поднимает
миграции до head): удаление проекта/задачи — сырым SQL одной инструкцией, без
usecase (сценарий удаления — отдельная задача 4.7.3). Состав связанных записей —
приложение 8.2: чеклисты с пунктами, ветка, документы/прогоны/пункты протоколов
ПСИ, история, прогоны агентов с логами, хроника с тяжёлым содержимым, комментарии,
метки, исполнители, артефакты (включая handoff), связи, проверки/утверждения/
неизвестности/вопросы.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import text as sa_text
from sqlalchemy.exc import IntegrityError

# Проекты/коды тестовых данных: мнемоника с префиксом CD — чистится в начале
# каждого теста (фикстура TRUNCATE'ит операционные таблицы, но не project).
_CD = "CD%"

# AC-4.7.1.3: восемь затронутых объявлений FK — имя в каталоге базы (pg_constraint)
# и действие удаления. Ожидаемое действие — канон СТ §4.7.1.4; из него же выводится
# и объявление в модели (модель обязана совпадать с базой — AC-4.7.1.3).
# Плюс контрольный пункт В-1: task.story_id остаётся БЕЗ каскада (защитная сетка).
EXPECTED_FKS: list[tuple[str, str, str, str | None]] = [
    ("task", "project_id", "fk_task_project_id_project", "CASCADE"),
    ("checklist", "task_id", "fk_checklist_task_id_task", "CASCADE"),
    ("task_branch", "task_id", "fk_task_branch_task_id_task", "CASCADE"),
    ("psi_document", "story_id", "fk_psi_document_story_id_task", "CASCADE"),
    ("psi_run", "psi_doc_id", "fk_psi_run_psi_doc_id_psi_document", "CASCADE"),
    ("checklist_item", "bug_task_id", "fk_checklist_item_bug_task_id_task", "SET NULL"),
    # два ранее расходившихся объявления (модель молчала, база очищала ссылку)
    ("checklist_item", "linked_task_id", "fk_checklist_item_linked_task", "SET NULL"),
    ("psi_run_item", "item_id", "fk_psi_run_item_item_id_checklist_item", "SET NULL"),
]
# контрольный пункт В-1 (не входит в восемь — защитная сетка, СТ §4.7.1.2 п.4)
STORY_GRID = ("task", "story_id", "fk_task_story_id_task", None)

# коды pg_constraint.confdeltype для действий ON DELETE
ACTION_CODES = {"CASCADE": "c", "SET NULL": "n", None: "a"}


def _model_action(table_obj, column: str) -> str | None:
    """Действие ON DELETE, объявленное в модели (ровно один FK на колонку)."""
    fks = table_obj.columns[column].foreign_keys
    assert len(fks) == 1, f"{table_obj.name}.{column}: ожидался один FK, найдено {len(fks)}"
    return next(iter(fks)).ondelete


def _char(value) -> str:
    """confdeltype приходит из asyncpg как bytes(\"char\")."""
    return value.decode() if isinstance(value, bytes) else value


async def _cleanup_projects(session) -> None:
    """Тестовые проекты CD% без задач (операционные таблицы почищены фикстурой)."""
    await session.execute(sa_text("DELETE FROM project WHERE mnemonic LIKE :m"), {"m": _CD})
    await session.commit()


async def _ref(session) -> dict:
    """Справочные id из seed: проект, тип, версия потока, автор (образец test_migrations.py)."""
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
    """INSERT ... RETURNING id: id генерирует база (gen_random_uuid), имена колонок
    в кавычках — среди них есть зарезервированное check."""
    cols = ", ".join(f'"{c}"' for c in ("id", *values))
    placeholders = ", ".join(("gen_random_uuid()", *(f":{c}" for c in values)))
    return (
        await session.execute(
            sa_text(f"INSERT INTO {table} ({cols}) VALUES ({placeholders}) RETURNING id"), values
        )
    ).scalar_one()


async def _insert_pair(session, table: str, **values) -> None:
    """Для составных ключей без id-колонки (task_tag, task_assignee)."""
    cols = ", ".join(f'"{c}"' for c in values)
    placeholders = ", ".join(f":{c}" for c in values)
    await session.execute(sa_text(f"INSERT INTO {table} ({cols}) VALUES ({placeholders})"), values)


async def _count(session, table: str, where: str, params: dict) -> int:
    return (
        await session.execute(sa_text(f"SELECT count(*) FROM {table} WHERE {where}"), params)
    ).scalar_one()


# --- AC-4.7.1.1: проект с задачей всех видов связанных записей удаляется одной инструкцией ---


async def test_ac_4_7_1_1_project_delete_cascades_all_related_rows(session):
    await _cleanup_projects(session)
    ref = await _ref(session)
    project = await _make_project(session, "CD1", "Каскадный проект")
    foreign_project = await _make_project(session, "CD2", "Другой проект")
    story = await _make_task(session, ref, project, "CD-101", "История с полным составом", None)
    child = await _make_task(session, ref, project, "CD-102", "Подзадача истории", story)
    foreign_task = await _make_task(session, ref, foreign_project, "CD-103", "Чужая задача", None)

    # чеклисты всех четырёх видов с пунктами (§8.2 «чеклисты и пункты»)
    checklists = {
        kind: await _insert(session, "checklist", task_id=story, kind=kind)
        for kind in ("developer", "reviewer", "tester", "psi")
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
    # ветка задачи (§8.2 «ветки задач» — строка удаляется, файлы на диске не трогаются)
    branch = await _insert(
        session,
        "task_branch",
        task_id=child,
        branch_name="task/CD-102",
        worktree_path="/tmp/wt-cd-102",
    )
    # документ ПСИ истории + прогон + пункт протокола, связанный с пунктом чеклиста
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
    # прогон агента с живым логом (§8.2 «прогоны агентов и их логи»)
    task_run = await _insert(
        session, "task_run", task_id=child, agent_id=ref["author"], status_key="in_progress"
    )
    run_log = await _insert(
        session, "task_run_log", run_id=task_run, seq=1, kind="prompt", text="промт"
    )
    # хроника с тяжёлым содержимым: строка хроники уходит, payload — до своего ретеншена
    payload = await _insert(
        session,
        "chronicle_payload",
        body="промт целиком",
        expires_at=datetime.now(timezone.utc) + timedelta(days=1),
    )
    chronicle = await _insert(
        session,
        "chronicle",
        task_id=child,
        event_type="field",
        author_kind="human",
        message="событие",
        payload_id=payload,
    )
    # комментарий, метка, исполнитель, артефакт-передача (4-й вид, миграция 0025)
    comment = await _insert(
        session, "task_comment", task_id=story, author_id=ref["author"], body="комментарий"
    )
    tag = await _insert(session, "tag", label="cascade-tag-cd", is_author=False)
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
    # связь с задачей ДРУГОГО проекта: связь уходит, чужая задача остаётся (§8.2)
    relation = await _insert(
        session, "task_relation", from_task=child, to_task=foreign_task, kind="do_after"
    )
    # проверки, утверждения, неизвестности, вопросы (миграция 0021)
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
        question_hash="cd-hash-1",
        severity="low",
        status="open",
    )
    question = await _insert(
        session,
        "task_question",
        task_id=child,
        question="вопрос человеку",
        kind="question",
    )
    await session.commit()

    # удаление проекта ОДНОЙ инструкцией (AC-4.7.1.1)
    await session.execute(sa_text("DELETE FROM project WHERE id = :p"), {"p": project})
    await session.commit()

    # все связанные строки отсутствуют (§8.2)
    for table, row_id in [
        ("task", story),
        ("task", child),
        ("task_branch", branch),
        ("psi_document", doc),
        ("psi_run", psi_run),
        ("psi_run_item", run_item),
        ("task_run", task_run),
        ("task_run_log", run_log),
        ("chronicle", chronicle),
        ("task_comment", comment),
        ("task_artifact", artifact),
        ("task_relation", relation),
        ("task_check", check),
        ("task_claim", claim),
        ("unknown", unknown),
        ("task_question", question),
        *[("checklist", cl_id) for cl_id in checklists.values()],
        ("checklist_item", dev_item),
        ("checklist_item", psi_item),
    ]:
        assert await _count(session, table, "id = :i", {"i": row_id}) == 0, (
            f"{table} {row_id} пережил удаление проекта"
        )
    assert await _count(session, "task_tag", "task_id = :i", {"i": story}) == 0
    assert await _count(session, "task_assignee", "task_id = :i", {"i": story}) == 0

    # что остаётся (§8.2 «Что остаётся»): метка общесистемная, тяжёлое содержимое
    # хроники живёт до собственного срока хранения, чужая задача не тронута
    assert await _count(session, "tag", "id = :i", {"i": tag}) == 1
    assert await _count(session, "chronicle_payload", "id = :i", {"i": payload}) == 1
    assert await _count(session, "task", "id = :i", {"i": foreign_task}) == 1


# --- AC-4.7.1.2: удаление задачи-бага очищает ссылки пункта ПСИ, пункт остаётся ---


async def test_ac_4_7_1_2_delete_bug_task_clears_psi_item_links(session):
    await _cleanup_projects(session)
    ref = await _ref(session)
    project = await _make_project(session, "CD1", "Проект с пунктом ПСИ")
    other_project = await _make_project(session, "CD2", "Проект с багом")
    task = await _make_task(session, ref, project, "CD-201", "История с пунктом ПСИ", None)
    bug = await _make_task(session, ref, other_project, "CD-202", "Баг другого проекта", None)

    checklist = await _insert(session, "checklist", task_id=task, kind="psi")
    item = await _insert(
        session,
        "checklist_item",
        checklist_id=checklist,
        position=1,
        kind="item",
        status="todo",
        text="пункт с багом",
        bug_task_id=bug,
        linked_task_id=bug,
    )
    await session.commit()

    # удаление задачи-бага другого проекта — одной инструкцией, без правки ссылок
    await session.execute(sa_text("DELETE FROM task WHERE id = :b"), {"b": bug})
    await session.commit()

    # пункт остался, обе ссылки на задачу очищены (СТ §4.7.1.2 п.3)
    assert await _count(session, "checklist_item", "id = :i", {"i": item}) == 1
    row = (
        await session.execute(
            sa_text("SELECT bug_task_id, linked_task_id FROM checklist_item WHERE id = :i"),
            {"i": item},
        )
    ).one()
    assert row.bug_task_id is None and row.linked_task_id is None, (
        row.bug_task_id,
        row.linked_task_id,
    )


# --- AC-4.7.1.3: поведение ключей в базе совпадает с объявлением в модели ---


async def test_ac_4_7_1_3_catalog_matches_model_ondelete(session):
    from repository.models import (
        Checklist,
        ChecklistItem,
        PsiDocument,
        PsiRun,
        PsiRunItem,
        Task,
        TaskBranch,
    )

    tables = {
        t.__tablename__: t.__table__
        for t in (Task, Checklist, ChecklistItem, TaskBranch, PsiDocument, PsiRun, PsiRunItem)
    }
    for table, column, name, expected in [*EXPECTED_FKS, STORY_GRID]:
        # объявление модели совпадает с каноном СТ §4.7.1.4
        declared = _model_action(tables[table], column)
        assert declared == expected, (
            f"модель {table}.{column}: ondelete={declared!r}, ожидается {expected!r}"
        )
        # каталог базы: имя и действие (имя — сверка с pg_constraint, как в СТ §4.7.1.4)
        rows = (
            await session.execute(
                sa_text(
                    "SELECT con.conname, con.confdeltype FROM pg_constraint con "
                    "JOIN pg_attribute att ON att.attrelid = con.conrelid "
                    "AND att.attnum = con.conkey[1] "
                    "WHERE con.contype = 'f' AND con.conrelid = to_regclass(:tbl) "
                    "AND att.attname = :col"
                ),
                {"tbl": f"public.{table}", "col": column},
            )
        ).all()
        assert [r.conname for r in rows] == [name], (
            f"{table}.{column}: в каталоге {[r.conname for r in rows]}, ожидается {[name]}"
        )
        assert _char(rows[0].confdeltype) == ACTION_CODES[expected], (
            f"{table}.{column} ({name}): действие в базе {_char(rows[0].confdeltype)!r}, "
            f"в модели {declared!r}"
        )


# --- AC-4.7.1.4 (КЛЮЧЕВОЙ, В-1): чужие задачи в историях блокируют удаление ---


async def test_ac_4_7_1_4_foreign_story_tasks_block_until_unlinked(session):
    await _cleanup_projects(session)
    ref = await _ref(session)
    project = await _make_project(session, "CD1", "Проект с историей")
    other_project = await _make_project(session, "CD2", "Проект чужой задачи")
    story = await _make_task(session, ref, project, "CD-301", "История", None)
    own_child = await _make_task(session, ref, project, "CD-302", "Своя подзадача", story)
    foreign_child = await _make_task(
        session, ref, other_project, "CD-303", "Чужая подзадача в истории", story
    )
    await session.commit()

    # чужая задача в истории удаляемого проекта БЛОКИРУЕТ удаление (защитная сетка
    # В-1: ключ task.story_id остаётся без каскада)
    with pytest.raises(IntegrityError, match="fk_task_story_id_task"):
        await session.execute(sa_text("DELETE FROM project WHERE id = :p"), {"p": project})
    await session.rollback()
    # откат отклонённой инструкции: ничего не удалено, чужая задача на месте
    assert await _count(session, "task", "id = :i", {"i": foreign_child}) == 1
    assert await _count(session, "task", "id = :i", {"i": story}) == 1

    # отвязка чужих задач (в продукте — сценарий 4.7.3; здесь — тем же UPDATE)
    await session.execute(
        sa_text("UPDATE task SET story_id = NULL WHERE story_id = :s AND project_id <> :p"),
        {"s": story, "p": project},
    )
    await session.commit()

    # после отвязки удаление проходит: свои удалены, чужая осталась
    await session.execute(sa_text("DELETE FROM project WHERE id = :p"), {"p": project})
    await session.commit()
    assert await _count(session, "task", "id = :i", {"i": story}) == 0
    assert await _count(session, "task", "id = :i", {"i": own_child}) == 0
    assert await _count(session, "task", "id = :i", {"i": foreign_child}) == 1
    row = (
        await session.execute(
            sa_text("SELECT project_id, story_id FROM task WHERE id = :i"),
            {"i": foreign_child},
        )
    ).one()
    assert row.project_id == other_project and row.story_id is None
