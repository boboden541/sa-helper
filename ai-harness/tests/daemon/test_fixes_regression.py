"""Регрессии исправлений: await чеклиста, изоляция ПСИ, паузы interrupt/success."""

from __future__ import annotations

import datetime as dt

import pytest
import sqlalchemy as sa
from repository.models import Checklist, ChecklistItem, PsiDocument, PsiRun, Task, User

from daemon.config import load_daemon_settings, retry_pauses_minutes
from daemon.runner.agent_runner import RunReport
from daemon.runner.reservation import reserve_task
from daemon.scheduler.scheduler import Daemon, _next_retry_at
from tests.daemon.test_heartbeat_retry import _maker, _ready_task


async def test_agent_checklist_add_is_applied(_test_db):
    """Агент добавляет пункт чеклиста — пункт появляется (регрессия пропущенного await)."""
    agent_id, code = await _ready_task(_test_db)
    maker = _maker(_test_db)
    daemon = Daemon(maker, runner=None)
    async with maker() as s:
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        s.add(Checklist(task_id=task.id, kind="developer"))
        await s.commit()
        report = RunReport(
            status="success",
            summary_md="ok",
            checklist_updates=[
                {"checklist_kind": "developer", "text": "новый пункт", "new_status": "todo"}
            ],
        )
        await daemon._apply_checklist_updates(s, task, report)
        items = (
            (
                await s.execute(
                    sa.select(ChecklistItem.text)
                    .where(ChecklistItem.kind == "item")
                    .order_by(ChecklistItem.position)
                )
            )
            .scalars()
            .all()
        )
    assert items == ["новый пункт"]


async def test_psi_document_isolated_per_story(_test_db):
    """get_document возвращает только прогоны своей истории (регрессия утечки)."""
    from domain.model.validators import DomainError
    from usecase.story.psi import get_document

    async with _maker(_test_db)() as s:
        await s.execute(
            sa.text("TRUNCATE task, psi_document, psi_run, psi_run_item RESTART IDENTITY CASCADE")
        )
        author = (await s.execute(sa.select(User).where(User.name == "Алексей"))).scalar_one()
        id_a = (
            await s.execute(
                sa.text(
                    "INSERT INTO task (id, project_id, code, task_type_id, title, "
                    "description_md, status_key, flow_version_id, priority, author_id) "
                    "SELECT gen_random_uuid(), p.id, 'AH-STORY-A', t.id, 'S', '', "
                    "'qa_ready', fv.id, "
                    "'medium', :a FROM project p, task_type t, flow_version fv "
                    "WHERE p.mnemonic='AH' AND t.key='story' AND fv.task_type_id = t.id "
                    "AND fv.is_current RETURNING id"
                ),
                {"a": str(author.id)},
            )
        ).scalar_one()
        doc_a = PsiDocument(story_id=id_a, version=1, author_id=author.id)
        s.add(doc_a)
        await s.flush()
        s.add(PsiRun(psi_doc_id=doc_a.id, run_by=author.id, passed=1, failed=0))
        await s.execute(
            sa.text(
                "INSERT INTO task (id, project_id, code, task_type_id, title, "
                "description_md, status_key, flow_version_id, priority, author_id) "
                "SELECT gen_random_uuid(), p.id, 'AH-STORY-B', t.id, 'S', '', 'qa_ready', fv.id, "
                "'medium', :a FROM project p, task_type t, flow_version fv "
                "WHERE p.mnemonic='AH' AND t.key='story' AND fv.task_type_id = t.id "
                "AND fv.is_current"
            ),
            {"a": str(author.id)},
        )
        await s.commit()

    async with _maker(_test_db)() as s:
        doc = await get_document(s, "AH-STORY-A")
        assert len(doc["runs"]) == 1  # только свой прогон, не всех историй
        with pytest.raises(DomainError):
            await get_document(s, "AH-STORY-B")  # у B нет ПСИ — раньше отдал бы чужие


async def test_interrupt_and_same_status_success_pause(_test_db):
    """Перехват человеком и успех без перехода → максимальная пауза перед повтором."""
    agent_id, code = await _ready_task(_test_db, status="in_progress")
    cfg = (
        await load_daemon_settings.__wrapped__(_test_db)
        if hasattr(load_daemon_settings, "__wrapped__")
        else None
    )
    maker = _maker(_test_db)
    async with maker() as s:
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        cfg = await load_daemon_settings(s)
        pauses = retry_pauses_minutes(cfg)
        now = dt.datetime.now(dt.timezone.utc)

        # успех на том же статусе без изменений → максимальная пауза (не вечный цикл)
        await reserve_task(s, task.id, agent_id, "in_progress")
        from daemon.runner.reservation import release_reservation

        await release_reservation(s, task.id, "success")
        task.stall_count = 1
        await s.commit()
        nxt = await _next_retry_at(s, task.id, "in_progress", cfg)
        assert nxt is not None and nxt > now + dt.timedelta(minutes=pauses[-1] - 1)

        # тот же успех, но прогон продвинул работу → первая ступень
        task.stall_count = 0
        await s.commit()
        nxt_p = await _next_retry_at(s, task.id, "in_progress", cfg)
        assert nxt_p is not None and nxt_p < now + dt.timedelta(minutes=pauses[0] + 1)

        # перехват человеком → тоже максимальная пауза (тихое окно)
        await reserve_task(s, task.id, agent_id, "in_progress")
        await release_reservation(s, task.id, "interrupted")
        nxt2 = await _next_retry_at(s, task.id, "in_progress", cfg)
        assert nxt2 is not None and nxt2 > now + dt.timedelta(minutes=pauses[-1] - 1)

        # обычный failed → растущая серия от 1 минуты
        await reserve_task(s, task.id, agent_id, "in_progress")
        await release_reservation(s, task.id, "failed")
        nxt3 = await _next_retry_at(s, task.id, "in_progress", cfg)
        assert nxt3 is not None and nxt3 < now + dt.timedelta(minutes=pauses[0] + 1)


async def test_pause_reason_codes_skip_retry_ladder(_test_db):
    """AH-290 (СТ FNR_17 §4.4.1.5): прогоны, закрытые передачей работы
    (interrupted + код handoff/paused), паузу повторного запуска НЕ создают —
    _next_retry_at возвращает None, задача стартует на первом тике после
    снятия паузы. Обычный failed с любым кодом — прежняя растущая серия."""
    agent_id, code = await _ready_task(_test_db, status="in_progress")
    maker = _maker(_test_db)
    from daemon.runner.reservation import release_reservation

    async with maker() as s:
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        cfg = await load_daemon_settings(s)
        pauses = retry_pauses_minutes(cfg)
        now = dt.datetime.now(dt.timezone.utc)

        await reserve_task(s, task.id, agent_id, "in_progress")
        await release_reservation(s, task.id, "interrupted", reason_code="handoff")
        assert await _next_retry_at(s, task.id, "in_progress", cfg) is None, (
            "handoff не создаёт паузу повторного запуска"
        )

        await reserve_task(s, task.id, agent_id, "in_progress")
        await release_reservation(s, task.id, "interrupted", reason_code="paused")
        assert await _next_retry_at(s, task.id, "in_progress", cfg) is None, (
            "paused не создаёт паузу повторного запуска"
        )

        # обычный failed (любой код причины) — прежняя серия от 1 минуты
        await reserve_task(s, task.id, agent_id, "in_progress")
        await release_reservation(s, task.id, "failed", reason_code="denied_gate")
        nxt = await _next_retry_at(s, task.id, "in_progress", cfg)
        assert nxt is not None and nxt < now + dt.timedelta(minutes=pauses[0] + 1)


async def test_report_creates_missing_checklist_and_relations(_test_db):
    """Дефект 29.10.2026: чеклист с item_position на задаче без чеклиста тихо
    не применялся (UPDATE не попадал ни в одну строку) — декомпозиция Планировщика
    пропадала, гейт отклонял переход, сжигая попытки по ~100К токенов.
    Связи (relations_updates) вообще не было в контракте — «что сначала, что
    потом» агент выразить не мог."""
    agent_id, code = await _ready_task(_test_db)
    maker = _maker(_test_db)
    daemon = Daemon(maker, runner=None)
    async with maker() as s:
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        # сосед для связи
        await s.execute(
            sa.text(
                "INSERT INTO task (id, project_id, code, task_type_id, title, description_md, "
                "status_key, flow_version_id, priority, author_id) "
                "SELECT gen_random_uuid(), p.id, 'AH-999', t.id, 'Сосед', '', 'todo', fv.id, "
                "'medium', u.id FROM project p, task_type t, flow_version fv, \"user\" u "
                "WHERE p.mnemonic='AH' AND t.key='common_task' AND fv.task_type_id=t.id "
                "AND fv.is_current AND u.name='Алексей'"
            )
        )
        await s.commit()

        report = RunReport(
            status="success",
            summary_md="план готов",
            checklist_updates=[
                {
                    "checklist_kind": "developer",
                    "item_position": 1,
                    "new_status": "todo",
                    "text": "пункт один",
                },
                {
                    "checklist_kind": "developer",
                    "item_position": 2,
                    "new_status": "todo",
                    "text": "пункт два",
                },
            ],
            relations_updates=[
                {"task_code": "AH-999", "kind": "blocked_by", "note": "сначала сосед"},
            ],
        )
        await daemon._apply_checklist_updates(s, task, report)
        await daemon._apply_relations(s, task, report)

        items = (
            await s.execute(
                sa.text(
                    "SELECT ci.position, ci.text FROM checklist_item ci "
                    "JOIN checklist c ON c.id = ci.checklist_id "
                    "WHERE c.task_id = :t AND c.kind='developer' ORDER BY ci.position"
                ),
                {"t": str(task.id)},
            )
        ).all()
        assert [(r[0], r[1]) for r in items] == [(1, "пункт один"), (2, "пункт два")]

        rel = (
            (
                await s.execute(
                    sa.text("SELECT kind FROM task_relation WHERE from_task = :t"),
                    {"t": str(task.id)},
                )
            )
            .scalars()
            .all()
        )
        assert rel == ["blocked_by"]


async def test_report_updates_existing_item_by_position(_test_db):
    """Существующий пункт по позиции обновляет статус, а не создаёт дубликат."""
    agent_id, code = await _ready_task(_test_db)
    maker = _maker(_test_db)
    daemon = Daemon(maker, runner=None)
    async with maker() as s:
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        s.add(Checklist(task_id=task.id, kind="developer"))
        s.add(
            ChecklistItem(
                checklist_id=(
                    await s.execute(
                        sa.text("SELECT id FROM checklist WHERE task_id = :t AND kind='developer'"),
                        {"t": str(task.id)},
                    )
                ).scalar_one(),
                position=1,
                kind="item",
                text="пункт один",
                status="todo",
            )
        )
        await s.commit()
        report = RunReport(
            status="success",
            summary_md="",
            checklist_updates=[
                {
                    "checklist_kind": "developer",
                    "item_position": 1,
                    "new_status": "done",
                    "text": "пункт один",
                }
            ],
        )
        await daemon._apply_checklist_updates(s, task, report)
        rows = (
            await s.execute(
                sa.text(
                    "SELECT ci.status, ci.text FROM checklist_item ci "
                    "JOIN checklist c ON c.id = ci.checklist_id "
                    "WHERE c.task_id = :t AND c.kind='developer'"
                ),
                {"t": str(task.id)},
            )
        ).all()
        assert rows == [("done", "пункт один")]


async def test_launch_skips_hard_blocked_tasks(_test_db):
    """Жёсткая связь blocked_by на незакрытую задачу: демон НЕ берёт задачу в
    работу (без резерва и прогона) — иначе агент сжигает попытки на отказе
    гейта, ожидая блокер (VITRINA-36, 29.10.2026)."""
    agent_id, code = await _ready_task(_test_db)
    maker = _maker(_test_db)
    _daemon = Daemon(maker, runner=None)
    async with maker() as s:
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        # сосед-блокер в todo (не done)
        await s.execute(
            sa.text(
                "INSERT INTO task (id, project_id, code, task_type_id, title, description_md, "
                "status_key, flow_version_id, priority, author_id) "
                "SELECT gen_random_uuid(), p.id, 'AH-998', t.id, 'Блокер', '', 'todo', fv.id, "
                "'medium', u.id FROM project p, task_type t, flow_version fv, \"user\" u "
                "WHERE p.mnemonic='AH' AND t.key='common_task' AND fv.task_type_id=t.id "
                "AND fv.is_current AND u.name='Алексей'"
            )
        )
        other = (await s.execute(sa.text("SELECT id FROM task WHERE code='AH-998'"))).scalar_one()
        await s.execute(
            sa.text(
                "INSERT INTO task_relation (id, from_task, to_task, kind) "
                "VALUES (gen_random_uuid(), :a, :b, 'blocked_by')"
            ),
            {"a": str(task.id), "b": str(other)},
        )
        await s.commit()

    class _NoRunner:
        async def run(self, req):  # не должен вызваться
            raise AssertionError("агент запущен на hard-blocked задаче")

        def __init__(self):  # noqa: D401
            self.requests = []

    daemon2 = Daemon(maker, runner=_NoRunner())
    async with maker() as s:
        cfg = {
            "daemon.max_attempts": "3",
            "daemon.max_parallel": "4",
            "daemon.timeout_start_seconds": "300",
            "daemon.timeout_work_seconds": "1800",
            "daemon.retry_pauses_minutes": "1,5,15",
            "agents.tools_dir": "",
        }
        launched = await daemon2._launch_ready(s, cfg)
        # заблокированная связью задача пропущена; сам блокер (без связей) запущен
        assert launched == 1
        assert (
            await s.execute(sa.text("SELECT reserved_by FROM task WHERE code = :c"), {"c": code})
        ).scalar_one() is None
        # гасим запущенную демоном asyncio-задачу, чтобы соединения закрылись
        import asyncio

        for t in daemon2._active.values():
            t.cancel()
        await asyncio.gather(*daemon2._active.values(), return_exceptions=True)


async def test_report_artifact_is_saved(_test_db):
    """Дефект 29.10.2026: artifact_md из JSON-отчёта агента никогда не
    сохранялся — гейт cond_artifact отклонял переходы («не заполнен артефакт
    этапа»), хотя агент честно писал отчёт (AH-130, 3 попытки сгорели)."""
    agent_id, code = await _ready_task(_test_db)
    maker = _maker(_test_db)
    daemon = Daemon(maker, runner=None)
    async with maker() as s:
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        report = RunReport(
            status="success",
            summary_md="готово",
            artifact_md="# Отчёт о ревью\n- пункт 1: пройдено",
            artifact_kind="review_report",
        )
        await daemon._apply_report(
            s,
            task,
            (await s.execute(sa.select(User).where(User.name == "Разработчик"))).scalar_one(),
            report,
            {},
        )
        rows = (
            await s.execute(
                sa.text(
                    "SELECT kind, version, left(body_md, 20) FROM task_artifact WHERE task_id = :t"
                ),
                {"t": str(task.id)},
            )
        ).all()
        assert rows == [("review_report", 1, "# Отчёт о ревью\n- пу")]


async def test_infra_failure_blocks_without_burning_attempts(_test_db):
    """Детерминированный сбой окружения (git/шифрование) → задача сразу blocked
    с причиной-stderr, попытки не сжигаются. Ретраить такой отказ бессмысленно:
    агент даже не начинал, а каждый повтор читает кэш-префикс (шторм 29.10:
    306 прогонов на один git-сбой — 76% всех сбоев эры). GitError теперь несёт
    stderr в сообщении — диагноз виден в карточке, а не только в логах."""
    import asyncio

    from infrastructure.git.worktree import GitError
    from repository.models import Chronicle, TaskRun

    from daemon.scheduler.scheduler import Daemon

    agent_id, code = await _ready_task(_test_db)
    maker = _maker(_test_db)

    class _WorktreeBroken(Daemon):
        async def _ensure_worktree(self, session, task):
            raise GitError(
                "git config core.longpaths true failed",
                "fatal: unable to access '.git/config.lock': File exists",
            )

    daemon = _WorktreeBroken(maker, runner=None)
    async with maker() as s:
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        from daemon.runner.reservation import reserve_task

        assert await reserve_task(s, task.id, agent_id, "in_progress")

    await daemon._run_task(
        code,
        agent_id,
        "in_progress",
        {"daemon.timeout_start_seconds": "300", "daemon.timeout_work_seconds": "1800"},
    )
    await asyncio.sleep(0)

    async with maker() as s:
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        assert task.status_key == "blocked"
        assert task.retry_count == 0, "инфра-сбой не сжигает попытки"
        assert "config.lock" in (task.blocked_reason or ""), "stderr в причине блокировки"
        chron = (
            (
                await s.execute(
                    sa.select(Chronicle).where(
                        Chronicle.task_id == task.id, Chronicle.rule_code == "INFRA"
                    )
                )
            )
            .scalars()
            .all()
        )
        assert chron, "rule_code INFRA в хронике"
        run = (
            (await s.execute(sa.select(TaskRun).where(TaskRun.task_id == task.id))).scalars().one()
        )
        assert run.outcome == "failed"
        assert "config.lock" in (run.detail or "")


async def test_run_limit_blocks_and_warns(_test_db):
    """Общий лимит прогонов задачи (30.10.2026): после daemon.max_runs_per_task
    задача блокируется (rule_code RUN_LIMIT), до порога — разовое предупреждение
    «цикл не сходится». retry_count сбрасывается переходами, поэтому без этого
    лимита цикл «разработка↔ревью» легально сжигал сотни прогонов."""
    from repository.models import Chronicle, Notification

    from daemon.scheduler.scheduler import Daemon

    agent_id, code = await _ready_task(_test_db)
    maker = _maker(_test_db)

    async with maker() as s:
        task_id = (
            await s.execute(sa.text("SELECT id FROM task WHERE code = :c"), {"c": code})
        ).scalar_one()
        for n in range(3):
            await s.execute(
                sa.text(
                    "INSERT INTO task_run (id, task_id, agent_id, status_key, attempt_no, "
                    "finished_at, outcome) SELECT gen_random_uuid(), :t, :a, 'in_progress', :n, "
                    "now() - interval '2 hours', 'failed'"
                ),
                {"t": str(task_id), "a": str(agent_id), "n": n + 1},
            )
        await s.commit()

    daemon = Daemon(maker, runner=None)
    cfg = {
        "daemon.max_attempts": "3",
        "daemon.max_parallel": "4",
        "daemon.warn_runs_per_task": "2",
        "daemon.max_runs_per_task": "3",
        "daemon.timeout_start_seconds": "300",
        "daemon.timeout_work_seconds": "1800",
        "daemon.retry_pauses_minutes": "1,5,15",
        "agents.tools_dir": "",
    }

    async with maker() as s:
        launched = await daemon._launch_ready(s, cfg)
    assert launched == 0, "лимит прогонов: запуск не происходит"

    async with maker() as s:
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        assert task.status_key == "blocked"
        assert "лимит прогонов" in (task.blocked_reason or "")
        assert task.retry_count == 0
        rule = (
            (
                await s.execute(
                    sa.select(Chronicle).where(
                        Chronicle.task_id == task.id, Chronicle.rule_code == "RUN_LIMIT"
                    )
                )
            )
            .scalars()
            .all()
        )
        assert rule, "rule_code RUN_LIMIT в хронике"
        notifs = (
            (
                await s.execute(
                    sa.select(Notification).where(
                        Notification.code == code,
                        Notification.event_key == "cycle_not_converging",
                        Notification.resolved_at.is_(None),
                    )
                )
            )
            .scalars()
            .all()
        )
        assert len(notifs) == 1, "одно открытое предупреждение"


async def test_session_id_saved_from_event(_test_db):
    """session_id из init-события SDK пишется в task_run — без него resume
    следующего прогона невозможен."""
    from repository.models import TaskRun

    from daemon.scheduler.scheduler import Daemon

    class _SidRunner:
        async def run(self, req):
            await req.emit(
                "system", text="сессия агента запущена", data={"session_id": "sess-e2e-77"}
            )
            from daemon.runner.agent_runner import RunReport

            return RunReport(status="success", summary_md="ок")

    agent_id, code = await _ready_task(_test_db)
    maker = _maker(_test_db)
    daemon = Daemon(maker, _SidRunner())
    cfg = {
        "daemon.timeout_start_seconds": "300",
        "daemon.timeout_work_seconds": "1800",
        "daemon.max_attempts": "3",
    }
    async with maker() as s:
        task_id = (
            await s.execute(sa.text("SELECT id FROM task WHERE code = :c"), {"c": code})
        ).scalar_one()
        from daemon.runner.reservation import reserve_task

        assert await reserve_task(s, task_id, agent_id, "in_progress")
    # самодостаточность: активное подключение от backend-тестов провайдеров
    # не должно влиять (расшифровка чужого ключа = инфра-сбой прогона)
    async with maker() as s:
        await s.execute(sa.text("DELETE FROM connection"))
        await s.commit()
    await daemon._run_task(code, agent_id, "in_progress", cfg)
    async with maker() as s:
        run = (
            (await s.execute(sa.select(TaskRun).where(TaskRun.task_id == task_id))).scalars().one()
        )
        assert run.session_id == "sess-e2e-77"


def test_targeted_retry_block_content():
    """Прицельный перепрогон: блок называет причину гейта и перечисляет открытое;
    без причины или без открытых пунктов блок не строится (полный прогон)."""
    from daemon.scheduler.scheduler import targeted_retry_block

    block = targeted_retry_block(
        "чек-лист тестировщика: не закрыто 1 пункт",
        [{"kind": "tester", "position": 0, "text": "Подготовка окружения", "status": "todo"}],
    )
    assert block and "не закрыто 1 пункт" in block
    assert "Подготовка окружения" in block and "todo" in block
    assert "полный регресс не повторяй" in block

    assert (
        targeted_retry_block(None, [{"kind": "x", "position": 0, "text": "t", "status": "todo"}])
        is None
    )
    assert targeted_retry_block("причина", []) is None


def test_blocked_reason_takes_tail():
    """Причина блокировки — хвост summary (агент пишет причину в конце);
    срез по границе предложения, без обрыва на середине слова."""
    from daemon.scheduler.scheduler import blocked_reason_from_summary

    long = "Контурный прогон выполнен. " * 40 + "Итог: открыт П.8.6 — нужен BI-сервис."
    reason = blocked_reason_from_summary(long)
    assert reason.startswith("…")
    assert reason.endswith("нужен BI-сервис.")
    assert blocked_reason_from_summary("короткая причина") == "короткая причина"


def test_comments_string_not_char_split():
    """comments строкой вместо массива: один комментарий-строка, а не буквы
    (дефект 31.10: «К», «у», «т»… в карточке задачи)."""
    from daemon.runner.agent_runner import parse_report

    raw = '{"status": "blocked", "summary_md": "причина", "comments": "Кутнул окружение для Г8"}'
    report = parse_report(raw)
    assert report.comments == ["Кутнул окружение для Г8"]


async def test_soft_limit_does_not_burn_attempts(_test_db):
    """Мягкий лимит ходов — ПЛАНОВАЯ смена сессии, а не failure: попытка не
    сжигается (иначе 3 «смены» блокируют легитимно длинную задачу —
    VITRINA-1, 02.11.2026), исход interrupted даёт паузу до следующей смены."""

    from repository.models import TaskRun

    from daemon.runner.agent_runner import RunReport
    from daemon.scheduler.scheduler import Daemon

    agent_id, code = await _ready_task(_test_db, status="in_testing")
    maker = _maker(_test_db)
    daemon = Daemon(maker, runner=None)
    report = RunReport(
        status="failed",
        summary_md="Мягкий лимит ходов (120) — "
        "плановая смена сессии: прогресс в чеклисте и коммитах",
        outcome_code="soft_turns",
    )
    async with maker() as s:
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        from daemon.runner.reservation import reserve_task

        assert await reserve_task(s, task.id, agent_id, "in_testing")
    async with maker() as s:
        agent = await s.get(__import__("repository.models", fromlist=["User"]).User, agent_id)
        await daemon._apply_report(s, task, agent, report, {"daemon.max_attempts": "3"})
    async with maker() as s:
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        assert task.retry_count == 0, "смена сессии не сжигает попытку"
        assert task.status_key == "in_testing", "задача НЕ блокируется"
        run = (
            (await s.execute(sa.select(TaskRun).where(TaskRun.task_id == task.id))).scalars().one()
        )
        assert run.outcome == "interrupted"
