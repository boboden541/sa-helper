"""Заморозка автоматики демона по состоянию проектов (СТ FNR_17 §4.2.2).

AC-4.2.2.1–7: отбор кандидатов смотрит единый расчёт состояния (4.1.2) —
задачи «стоящих» проектов (пауза, архив, путь missing/readonly) не запускаются
и попыток не тратят; три правила автоматики (автоблокировка, зеркалирование
историй, автовозврат) исполняются только по проектам вне паузы и архива.
Ручные действия человека не заморожены (СТ п.9). Глобальная пауза — образец
tests/daemon/test_pause_freeze.py (AC-4.2.2.5, не дублируется).

Герметичность — по образцу test_pause_freeze.py: свой движок на цикле теста,
dispose и терминирование брошенных транзакций в фикстуре; project в TRUNCATE
не входит — свои проекты сеются с мнемониками FZ… и убираются адресно
(образец test_project_paths_tick.py).
"""

from __future__ import annotations

import asyncio
import uuid

import pytest
import sqlalchemy as sa
from repository.models import Assignment, Project, TaskType, User
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

# тот же список операционных таблиц, что tests/conftest.py (_TRUNCATE):
# справочники (project, task_type, flow_*, user) живут между тестами
_TRUNCATE = (
    "TRUNCATE task, task_tag, tag, chronicle, chronicle_payload, notification, "
    "task_run, task_run_log, task_relation, checklist, checklist_item, task_comment, "
    "task_assignee, task_artifact, task_branch, psi_document, psi_run, psi_run_item, "
    "eve_intent, assignment, dead_mnemonic, "
    "task_check, task_claim, task_question, unknown RESTART IDENTITY CASCADE"
)
_CLEAN_PROJECTS = "DELETE FROM project WHERE mnemonic LIKE 'FZ%'"


def _maker(engine):
    return async_sessionmaker(engine, expire_on_commit=False)


def _url() -> str:
    """URL тестовой БД — из TEST_DATABASE_URL (контест), как в соседних тестах."""
    import os

    return os.environ.get(
        "TEST_DATABASE_URL",
        "postgresql+asyncpg://harness:harness@localhost:5433/ai_harness_test",
    )


def _db_name() -> str:
    return _url().rsplit("/", 1)[-1]


@pytest.fixture
async def fengine(_test_db):
    """Свой движок на цикле теста + уборка и терминирование брошенных
    транзакций (иначе тики оставляют idle-in-transaction и вешают соседей)."""
    eng = create_async_engine(_url())
    async with _maker(eng)() as s:
        await s.execute(sa.text(_TRUNCATE))
        await s.execute(sa.text(_CLEAN_PROJECTS))
        await s.execute(sa.text("UPDATE project SET next_number = 1"))
        await s.commit()
    yield eng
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
            _db_name(),
        )
    finally:
        await aconn.close()


async def _add_project(
    eng,
    mnemonic: str,
    *,
    path: str,
    paused: bool = False,
    archived: bool = False,
    path_status: str = "unknown",
) -> uuid.UUID:
    """Свой проект (не сидовый AH): мнемоник FZ…, уборка адресная в фикстуре."""
    import datetime as dt

    async with _maker(eng)() as s:
        proj = Project(
            name=f"Проект {mnemonic}",
            mnemonic=mnemonic,
            path=path,
            is_archived=archived,
            paused=paused,
            # CHECK ck_project_pause_state: пауза с пустым paused_at запрещена
            paused_at=dt.datetime.now(dt.timezone.utc) if paused else None,
            path_status=path_status,
        )
        s.add(proj)
        await s.commit()
        return proj.id


async def _assign(eng, type_key: str, status_key: str, agent_name: str) -> None:
    """Назначение агента на пару тип×статус (идемпотентно, образец
    test_parallel_matrix.py:41-58)."""
    async with _maker(eng)() as s:
        type_id = (
            await s.execute(sa.select(TaskType.id).where(TaskType.key == type_key))
        ).scalar_one()
        agent = (await s.execute(sa.select(User).where(User.name == agent_name))).scalar_one()
        await s.execute(
            pg_insert(Assignment)
            .values(
                task_type_id=type_id, status_key=status_key, user_id=agent.id, mode="replacement"
            )
            .on_conflict_do_nothing()
        )
        await s.commit()


async def _task(
    eng,
    project_id: uuid.UUID,
    code: str,
    *,
    type_key: str = "common_task",
    status: str = "in_progress",
    story_id: uuid.UUID | None = None,
) -> uuid.UUID:
    """Задача в своём проекте; возвращает id."""
    async with _maker(eng)() as s:
        row = (
            await s.execute(
                sa.text(
                    "INSERT INTO task (id, project_id, code, task_type_id, title, "
                    "description_md, status_key, flow_version_id, priority, author_id, story_id) "
                    "SELECT gen_random_uuid(), :pid, :code, t.id, 'Тест заморозки', '', "
                    ":st, fv.id, 'medium', u.id, :sid "
                    'FROM task_type t, flow_version fv, "user" u '
                    "WHERE t.key = :tk AND fv.task_type_id = t.id "
                    "AND fv.is_current AND fv.is_published AND u.name = 'Алексей' "
                    "RETURNING id"
                ),
                {
                    "pid": str(project_id),
                    "code": code,
                    "st": status,
                    "sid": story_id,
                    "tk": type_key,
                },
            )
        ).one()
        await s.commit()
        return row[0]


async def _task_row(eng, code: str) -> dict | None:
    async with _maker(eng)() as s:
        row = (
            (
                await s.execute(
                    sa.text(
                        "SELECT status_key, retry_count, blocked_rule FROM task WHERE code = :c"
                    ),
                    {"c": code},
                )
            )
            .mappings()
            .one_or_none()
        )
        return dict(row) if row else None


async def _run_count(eng, code: str) -> int:
    async with _maker(eng)() as s:
        return (
            await s.execute(
                sa.text(
                    "SELECT count(*) FROM task_run WHERE task_id = "
                    "(SELECT id FROM task WHERE code = :c)"
                ),
                {"c": code},
            )
        ).scalar_one()


def _instant_runner():
    """FakeRunner с мгновенным успехом: прогон создаётся и закрывается без
    SDK и без смены статуса (задача остаётся на своём статусе)."""
    from daemon.runner.agent_runner import FakeRunner, RunReport

    def _script(req):
        return RunReport(status="success", summary_md="Тестовый прогон завершён")

    return FakeRunner(script=_script)


async def _drain(daemon) -> None:
    """Дождаться фоновых прогонов тика: незакрытые транзакции прогонов держат
    блокировки и ломают TRUNCATE уборки (образец test_parallel_matrix.py)."""
    for _ in range(200):
        if not daemon._active:
            return
        await asyncio.sleep(0.05)
    for t in list(daemon._active.values()):
        t.cancel()
    await asyncio.gather(*daemon._active.values(), return_exceptions=True)


async def _daemon(eng):
    from daemon.scheduler.scheduler import Daemon

    return Daemon(_maker(eng), _instant_runner())


# --- AC-4.2.2.1: пауза проекта держит задачу, соседний проект работает ------


async def test_ac_422_1_project_pause_holds_task_and_neighbor_runs(fengine, tmp_path):
    eng = fengine
    gone = tmp_path / "fz-paused-gone"  # не создаём: путь проекта стоит
    live = tmp_path / "fz-neighbor-live"
    live.mkdir()
    paused_pid = await _add_project(eng, "FZP", path=str(gone), paused=True)
    neighbor_pid = await _add_project(eng, "FZN", path=str(live))
    await _task(eng, paused_pid, "FZ-101", status="in_progress")
    await _task(eng, neighbor_pid, "FZ-102", status="in_progress")
    await _assign(eng, "common_task", "in_progress", "Разработчик")

    daemon = await _daemon(eng)
    try:
        for _ in range(3):
            await daemon.tick()
            await _drain(daemon)
    finally:
        await _drain(daemon)

    held = await _task_row(eng, "FZ-101")
    assert held["status_key"] == "in_progress", f"пауза держит статус, стал {held['status_key']}"
    assert held["retry_count"] == 0, "попытки на паузе не тратятся"
    assert await _run_count(eng, "FZ-101") == 0, "прогонов у задачи на паузе нет"

    assert await _run_count(eng, "FZ-102") >= 1, "задача соседнего проекта запущена"


# --- AC-4.2.2.2: путь missing держит, unknown запускает ---------------------


async def test_ac_422_2_path_missing_holds_unknown_launches(fengine, tmp_path):
    eng = fengine
    gone = tmp_path / "fz-missing-gone"  # не создаём: missing подтверждается тиком
    live = tmp_path / "fz-unknown-live"
    live.mkdir()
    missing_pid = await _add_project(eng, "FZM", path=str(gone), path_status="missing")
    unknown_pid = await _add_project(eng, "FZU", path=str(live), path_status="unknown")
    await _task(eng, missing_pid, "FZ-201", status="in_progress")
    await _task(eng, unknown_pid, "FZ-202", status="in_progress")
    await _assign(eng, "common_task", "in_progress", "Разработчик")

    daemon = await _daemon(eng)
    try:
        for _ in range(3):
            await daemon.tick()
            await _drain(daemon)
    finally:
        await _drain(daemon)

    held = await _task_row(eng, "FZ-201")
    assert held["status_key"] == "in_progress", f"missing держит статус, стал {held['status_key']}"
    assert held["retry_count"] == 0, "попытки при missing не тратятся"
    assert await _run_count(eng, "FZ-201") == 0, "прогонов у задачи с missing нет"

    assert await _run_count(eng, "FZ-202") >= 1, "unknown не блокирует запуск"


# --- посев «триптиха» правил: автоблокировка, зеркало, автовозврат ----------


async def _seed_rules_triplet(eng, project_id: uuid.UUID, prefix: str) -> dict:
    """Три мишени трёх правил в одном проекте:
    - <prefix>-T1: рабочий статус без агента — мишень автоблокировки (AUTO_BLOCK);
    - <prefix>-S (история, todo) с активным ребёнком <prefix>-C — мишень зеркала M1;
      у ребёнка есть агент (Ревьюер): иначе автоблокировка съест факт до зеркала
      (правила исполняются в порядке блок→зеркало→возврат);
    - <prefix>-B: blocked с закрытым блокиратором — мишень автовозврата."""
    await _task(eng, project_id, f"{prefix}-T1", status="in_progress")
    story = await _task(eng, project_id, f"{prefix}-S", type_key="story", status="todo")
    await _task(eng, project_id, f"{prefix}-C", status="in_review", story_id=story)
    await _assign(eng, "common_task", "in_review", "Ревьюер")
    blocked = await _task(eng, project_id, f"{prefix}-B", status="blocked")
    blocker = await _task(eng, project_id, f"{prefix}-D", status="done")
    async with _maker(eng)() as s:
        await s.execute(
            sa.text(
                "UPDATE task SET blocked_rule = 'LINKS', blocked_reason = 'blocked by "
                "закрытого блокера' WHERE code = :c"
            ),
            {"c": f"{prefix}-B"},
        )
        await s.execute(
            sa.text(
                "INSERT INTO task_relation (id, from_task, to_task, kind) "
                "VALUES (gen_random_uuid(), :me, :other, 'blocked_by')"
            ),
            {"me": str(blocked), "other": str(blocker)},
        )
        chk_id = (
            await s.execute(
                sa.text(
                    "INSERT INTO checklist (id, task_id, kind) "
                    "VALUES (gen_random_uuid(), :t, 'developer') RETURNING id"
                ),
                {"t": str(blocked)},
            )
        ).scalar_one()
        await s.execute(
            sa.text(
                "INSERT INTO checklist_item (id, checklist_id, position, kind, text, status) "
                "VALUES (gen_random_uuid(), :c, 1, 'item', 'шаг', 'done')"
            ),
            {"c": str(chk_id)},
        )
        await s.commit()
    return {"autoblock": f"{prefix}-T1", "story": f"{prefix}-S", "unblock": f"{prefix}-B"}


async def _assert_frozen(eng, codes: dict) -> None:
    """На «стоящем» проекте три правила молчат: статус не менялся ни у одной
    мишени (первое сообщение падения — какая мишень шевельнулась)."""
    t1 = await _task_row(eng, codes["autoblock"])
    assert t1["status_key"] == "in_progress", (
        f"автоблокировка не должна работать на стоящем проекте: "
        f"{codes['autoblock']} стал {t1['status_key']}"
    )
    story = await _task_row(eng, codes["story"])
    assert story["status_key"] == "todo", (
        f"зеркало не должно пересчитывать историю стоящего проекта: "
        f"{codes['story']} стал {story['status_key']}"
    )
    unblock = await _task_row(eng, codes["unblock"])
    assert unblock["status_key"] == "blocked", (
        f"автовозврат не должен работать на стоящем проекте: "
        f"{codes['unblock']} стал {unblock['status_key']}"
    )


async def _assert_applied(eng, codes: dict) -> None:
    """После снятия паузы/архива все три правила применяются на первом тике."""
    t1 = await _task_row(eng, codes["autoblock"])
    assert t1["status_key"] == "blocked", (
        f"автоблокировка догоняет после снятия: {codes['autoblock']} = {t1['status_key']}"
    )
    assert t1["blocked_rule"] == "AUTO_BLOCK"
    story = await _task_row(eng, codes["story"])
    assert story["status_key"] == "in_progress", (
        f"зеркало M1 догоняет после снятия: {codes['story']} = {story['status_key']}"
    )
    unblock = await _task_row(eng, codes["unblock"])
    assert unblock["status_key"] == "in_progress", (
        f"автовозврат догоняет после снятия: {codes['unblock']} = {unblock['status_key']}"
    )


# --- AC-4.2.2.3: пауза замораживает три правила; снятие — первый тик --------


async def test_ac_422_3_pause_freezes_three_rules_then_first_tick_applies(fengine, tmp_path):
    eng = fengine
    gone = tmp_path / "fz-pause-triplet"
    pid = await _add_project(eng, "FZ3", path=str(gone), paused=True)
    codes = await _seed_rules_triplet(eng, pid, "FZ3")

    daemon = await _daemon(eng)
    try:
        await daemon.tick()
        await _drain(daemon)
        await _assert_frozen(eng, codes)

        async with _maker(eng)() as s:
            # ck_project_pause_state: снятие паузы гасит и paused_at
            await s.execute(
                sa.text(
                    "UPDATE project SET paused = false, paused_at = NULL WHERE mnemonic = 'FZ3'"
                )
            )
            await s.commit()
        await daemon.tick()
        await _drain(daemon)
        await _assert_applied(eng, codes)
    finally:
        await _drain(daemon)


# --- AC-4.2.2.4: архив замораживает три правила; снятие — первый тик --------


async def test_ac_422_4_archive_freezes_three_rules_then_unarchive_applies(fengine, tmp_path):
    eng = fengine
    gone = tmp_path / "fz-archive-triplet"
    pid = await _add_project(eng, "FZ4", path=str(gone), archived=True)
    codes = await _seed_rules_triplet(eng, pid, "FZ4")

    daemon = await _daemon(eng)
    try:
        await daemon.tick()
        await _drain(daemon)
        await _assert_frozen(eng, codes)

        async with _maker(eng)() as s:
            await s.execute(
                sa.text("UPDATE project SET is_archived = false WHERE mnemonic = 'FZ4'")
            )
            await s.commit()
        await daemon.tick()
        await _drain(daemon)
        await _assert_applied(eng, codes)
    finally:
        await _drain(daemon)


# --- AC-4.2.2.6: история активного проекта пересчитывается по стоящим детям -


async def test_ac_422_6_active_project_story_recomputed_with_paused_children(fengine, tmp_path):
    eng = fengine
    live = tmp_path / "fz-active-story"
    live.mkdir()
    gone = tmp_path / "fz-standing-children"
    active_pid = await _add_project(eng, "FZ6", path=str(live))
    standing_pid = await _add_project(eng, "FZ6P", path=str(gone), paused=True)
    story = await _task(eng, active_pid, "FZ-601", type_key="story", status="todo")
    await _task(eng, standing_pid, "FZ-602", status="in_review", story_id=story)

    daemon = await _daemon(eng)
    try:
        await daemon.tick()
        await _drain(daemon)
    finally:
        await _drain(daemon)

    child = await _task_row(eng, "FZ-602")
    assert child["status_key"] == "in_review", (
        f"автоблокировка не трогает задачи стоящего проекта: FZ-602 стал {child['status_key']}"
    )
    story_row = await _task_row(eng, "FZ-601")
    assert story_row["status_key"] == "in_progress", (
        "история АКТИВНОГО проекта пересчитывается по задачам как раньше, "
        f"даже стоящим: стал {story_row['status_key']}"
    )


# --- негатив СТ п.6: история стоящего проекта не меняется -------------------


async def test_standing_project_story_not_recomputed(fengine, tmp_path):
    eng = fengine
    gone = tmp_path / "fz-standing-story"
    gone.mkdir(exist_ok=True)
    live = tmp_path / "fz-active-children"
    live.mkdir()
    standing_pid = await _add_project(eng, "FZ7", path=str(gone), paused=True)
    active_pid = await _add_project(eng, "FZ7A", path=str(live))
    story = await _task(eng, standing_pid, "FZ-701", type_key="story", status="todo")
    await _task(eng, active_pid, "FZ-702", status="in_review", story_id=story)
    await _assign(eng, "common_task", "in_review", "Ревьюер")  # ребёнок выживает тик

    daemon = await _daemon(eng)
    try:
        await daemon.tick()
        await _drain(daemon)
    finally:
        await _drain(daemon)

    child = await _task_row(eng, "FZ-702")
    assert child["status_key"] == "in_review", (
        f"ребёнок в активном проекте жив: стал {child['status_key']}"
    )
    story_row = await _task_row(eng, "FZ-701")
    assert story_row["status_key"] == "todo", (
        "история СТОЯЩЕГО проекта не пересчитывается в тике, даже когда статусы "
        f"её задач в другом проекте изменились: стал {story_row['status_key']}"
    )


# --- AC-4.2.2.7: ручной перевод не заморожен --------------------------------


async def test_ac_422_7_manual_transition_not_frozen_by_project_pause(fengine, tmp_path):
    from usecase.story.mirror import recompute_story_mirroring
    from usecase.task.transition import apply_transition

    eng = fengine
    gone = tmp_path / "fz-manual-standing"
    gone.mkdir(exist_ok=True)
    live = tmp_path / "fz-manual-active"
    live.mkdir()
    standing_pid = await _add_project(eng, "FZ8", path=str(gone), paused=True)
    active_pid = await _add_project(eng, "FZ8A", path=str(live))

    # задача стоящего проекта: человек переводит её как раньше (путь API)
    manual = await _task(eng, standing_pid, "FZ-801", status="in_progress")
    async with _maker(eng)() as s:
        chk_id = (
            await s.execute(
                sa.text(
                    "INSERT INTO checklist (id, task_id, kind) "
                    "VALUES (gen_random_uuid(), :t, 'developer') RETURNING id"
                ),
                {"t": str(manual)},
            )
        ).scalar_one()
        await s.execute(
            sa.text(
                "INSERT INTO checklist_item (id, checklist_id, position, kind, text, status) "
                "VALUES (gen_random_uuid(), :c, 1, 'item', 'шаг', 'done')"
            ),
            {"c": str(chk_id)},
        )
        await s.commit()

    # история АКТИВНОГО проекта: пересчёт по ручному действию (путь привязки
    # задачи к истории) работает при паузе её дочерней задачи
    story = await _task(eng, active_pid, "FZ-802", type_key="story", status="todo")
    await _task(eng, standing_pid, "FZ-803", status="in_review", story_id=story)

    async with _maker(eng)() as s:
        from repository.models import Task

        actor = (await s.execute(sa.select(User).where(User.name == "Алексей"))).scalar_one()
        task = await apply_transition(
            s, actor, "FZ-801", "review_ready", comment="Ручной перевод на ревью"
        )
        assert task.status_key == "review_ready", "ручной перевод не отклоняется паузой проекта"

        # ручной пересчёт истории (путь привязки задачи к истории,
        # controllers/tasks.py) — по прежним правилам, без заморозки
        story_obj = (await s.execute(sa.select(Task).where(Task.code == "FZ-802"))).scalar_one()
        rule = await recompute_story_mirroring(s, story_obj)

    assert rule == "M1", f"ручной пересчёт истории активного проекта работает, правило {rule}"
    story_row = await _task_row(eng, "FZ-802")
    assert story_row["status_key"] == "in_progress", (
        f"история активного проекта пересчитана вручную, стал {story_row['status_key']}"
    )
    child_row = await _task_row(eng, "FZ-803")
    assert child_row["status_key"] == "in_review"
