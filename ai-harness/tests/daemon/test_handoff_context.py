"""Handoff в контексте следующего прогона (СТ FNR_17 §4.3.4).

Последний закрытый прогон с кодом handoff|paused и записью документа — в
контекст нового прогона идёт секция «Handoff — документ предыдущего агента»
с ПОЛНЫМ текстом записи из БД (файл .harness/handoffs не читается — папка
может быть недоступна вместе с рабочей копией), блока последних действий нет.
Иная причина закрытия (лимит ходов, таймауты, нет отчёта) — прежний блок
последних действий. Решает причина закрытия ПОСЛЕДНЕГО прогона, а не свежесть
документа (AC-4.3.4.6). Тесты идут публичным путём — контекстом, с которым
раннер получил задачу (FakeRunner.requests[0].context_md).
"""

from __future__ import annotations

import os

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from daemon.runner.agent_runner import FakeRunner, RunReport
from daemon.scheduler.scheduler import Daemon

# та же БД, что у контеста (TEST_DATABASE_URL): своё имя ломает прогон с
# переопределённым URL (см. test_handoff_document.py)
URL = os.environ.get(
    "TEST_DATABASE_URL", "postgresql+asyncpg://harness:harness@localhost:5433/ai_harness_test"
)
CFG = {"daemon.timeout_start_seconds": "5", "daemon.timeout_work_seconds": "10"}

# документ агента (код handoff) — отличается от любого файла: доказательство,
# что контекст читает запись из БД, а не файл .harness/handoffs
DOC = "# Документ передачи\n\n## Сделано\n- разведка кода\n\n## Осталось\n- тесты\n"
# запасной документ демона (код paused) — с его обязательной пометкой
FALLBACK_DOC = (
    "# Документ передачи — AH-TEST\n\n"
    "> **Составлен демоном** — агент не оставил документ передачи; факты прогона.\n"
)

DOC_TITLE = "## Handoff — документ предыдущего агента"
ACT_TITLE = "## Handoff — последние действия предыдущего агента"


async def _mk_task(eng, status_key: str = "qa_ready"):
    """Задача на не-git статусе (без worktree) + агент; код, id агента и задачи."""
    async with async_sessionmaker(eng)() as s:
        await s.execute(
            sa.text(
                "TRUNCATE task, task_run, task_run_log, task_comment, chronicle, "
                "task_artifact, task_question, task_relation, checklist RESTART IDENTITY CASCADE"
            )
        )
        number = (
            await s.execute(
                sa.text(
                    "UPDATE project SET next_number = next_number + 1 "
                    "WHERE mnemonic='AH' RETURNING next_number"
                )
            )
        ).scalar_one()
        code = f"AH-{number - 1}"
        tid, agent = (
            await s.execute(
                sa.text(
                    "INSERT INTO task (id, project_id, code, task_type_id, title, "
                    "description_md, status_key, flow_version_id, priority, author_id) "
                    "SELECT gen_random_uuid(), p.id, :c, tt.id, 'Handoff-контекст', '', :sk, "
                    "fv.id, 'medium', u.id "
                    'FROM project p, task_type tt, flow_version fv, "user" u '
                    "WHERE p.mnemonic='AH' AND tt.key='common_task' "
                    "AND fv.task_type_id = tt.id AND fv.is_current AND fv.is_published "
                    "AND u.name='Алексей' RETURNING id, "
                    "(SELECT id FROM \"user\" WHERE name='Тестировщик')"
                ),
                {"c": code, "sk": status_key},
            )
        ).one()
        await s.commit()
    return code, str(agent), str(tid)


async def _mk_run(eng, tid, agent, status_key: str = "qa_ready", stop: bool = False, mark=""):
    """Прогон с опциональным стоп-запросом и логом действий (метка — уникальная
    строка в логе: по ней тест отличает, ЧЕЙ хвост попал в блок действий)."""
    async with async_sessionmaker(eng)() as s:
        run = (
            await s.execute(
                sa.text(
                    "INSERT INTO task_run (id, task_id, agent_id, status_key, attempt_no) "
                    "VALUES (gen_random_uuid(), :t, :a, :sk, 1) RETURNING id"
                ),
                {"t": tid, "a": agent, "sk": status_key},
            )
        ).scalar_one()
        if stop:
            await s.execute(
                sa.text("UPDATE task_run SET stop_requested_at = now() WHERE id = :r"),
                {"r": run},
            )
        await s.execute(
            sa.text(
                "INSERT INTO task_run_log (id, run_id, seq, kind, text) VALUES "
                "(gen_random_uuid(), :r, 1, 'tool', :m1), "
                "(gen_random_uuid(), :r, 2, 'thinking', :m2)"
            ),
            {
                "r": run,
                "m1": f"Edit report.py — правка блока {mark}".strip(),
                "m2": "сверяю контракт",
            },
        )
        await s.commit()
    return str(run)


async def _close_run(eng, run_id, outcome: str, reason: str, stopped=False, age_minutes=None):
    """Закрыть прогон вручную: исход, код причины; stopped — по запросу
    остановки (CHECK требует stop_requested_at), age_minutes — возраст старта
    для детерминированного порядка «последнего прогона»."""
    sets = ["outcome = :o", "reason_code = :rc", "finished_at = now()"]
    if stopped:
        sets.append("stopped_at = now()")
    if age_minutes is not None:
        sets.append(f"started_at = now() - interval '{int(age_minutes)} minutes'")
    async with async_sessionmaker(eng)() as s:
        await s.execute(
            sa.text(f"UPDATE task_run SET {', '.join(sets)} WHERE id = :r"),
            {"r": run_id, "o": outcome, "rc": reason},
        )
        await s.commit()


async def _add_artifact(eng, tid, agent, body: str, version: int = 1) -> None:
    """Запись документа передачи (kind='handoff') — как их пишет приём §4.3.3."""
    async with async_sessionmaker(eng)() as s:
        await s.execute(
            sa.text(
                "INSERT INTO task_artifact (id, task_id, kind, version, body_md, created_by) "
                "VALUES (gen_random_uuid(), :t, 'handoff', :v, :b, :a)"
            ),
            {"t": tid, "v": version, "b": body, "a": agent},
        )
        await s.commit()


async def _context(eng, tid, code, agent, status_key: str = "qa_ready") -> str:
    """Свежий прогон и контекст, с которым раннер получил задачу."""
    run = await _mk_run(eng, tid, agent, status_key)
    daemon = Daemon(async_sessionmaker(eng, expire_on_commit=False), FakeRunner())

    def script(req):
        return RunReport(status="success", summary_md="контекст получен")

    daemon.runner = FakeRunner(script=script)
    await daemon._run_task(code, agent, status_key, CFG, run)
    return daemon.runner.requests[0].context_md


async def test_ac_4_3_4_1_handoff_document_replaces_actions_block(_test_db, tmp_path):
    """AC-4.3.4.1: последний прогон закрыт кодом handoff — в контексте секция
    с ПОЛНЫМ текстом документа, раздела последних действий нет. Текст берётся
    из записи БД: файл .harness/handoffs с другим содержимым игнорируется."""
    eng = create_async_engine(URL)
    try:
        code, agent, tid = await _mk_task(eng)
        # файл с ЧУЖИМ текстом: если контекст читал бы файл, маркер попал бы
        repo = tmp_path / "repo"
        (repo / ".harness" / "handoffs").mkdir(parents=True)
        (repo / ".harness" / "handoffs" / f"{code}.md").write_text(
            "ТЕКСТ ИЗ ФАЙЛА — в контекст не должен попасть", encoding="utf-8"
        )
        async with async_sessionmaker(eng)() as s:
            await s.execute(
                sa.text("UPDATE project SET path = :p WHERE mnemonic='AH'"),
                {"p": str(repo)},
            )
            await s.commit()
        run1 = await _mk_run(eng, tid, agent, stop=True, mark="первый")
        await _close_run(eng, run1, "interrupted", "handoff", stopped=True)
        await _add_artifact(eng, tid, agent, DOC)

        ctx = await _context(eng, tid, code, agent)
        # секция с полным текстом: заголовок и текст идут встык — именно
        # механизм §4.3.4, а не случайное совпадение строки в карточке
        assert f"{DOC_TITLE}\n\n{DOC}" in ctx
        assert "ТЕКСТ ИЗ ФАЙЛА" not in ctx  # источник — база, не файл
        assert ACT_TITLE not in ctx  # блока действий нет
        assert "правка блока первый" not in ctx
        # документ приходит ТОЛЬКО секцией §4.3.4: в «Отчётах этапов» карточки
        # записи handoff больше не рендерятся (утечка AH-288 — усечённая копия
        # мимо секции; dossier §5.6)
        assert "### Отчёт handoff" not in ctx
        # resume не задет §4.3.4: прогоны handoff/paused в resume не попадают
        # (dossier §5.5 — проверено попутно, у остановленного прогона нет сессии)
    finally:
        await eng.dispose()


async def test_ac_4_3_4_2_paused_document_in_context(_test_db, tmp_path):
    """AC-4.3.4.2: код paused (запасной документ демона) — секция с этим
    документом (пометка «Составлен демоном»), действий нет."""
    eng = create_async_engine(URL)
    try:
        code, agent, tid = await _mk_task(eng)
        run1 = await _mk_run(eng, tid, agent, stop=True)
        await _close_run(eng, run1, "interrupted", "paused", stopped=True)
        await _add_artifact(eng, tid, agent, FALLBACK_DOC)

        ctx = await _context(eng, tid, code, agent)
        assert f"{DOC_TITLE}\n\n{FALLBACK_DOC}" in ctx
        assert "Составлен демоном" in ctx
        assert ACT_TITLE not in ctx
    finally:
        await eng.dispose()


@pytest.mark.parametrize(
    "outcome,reason",
    [
        ("failed", "turns_limit"),
        ("failed", "timeout_start"),
        ("failed", "timeout_work"),
        ("interrupted", "soft_turns"),
        ("interrupted", "no_report"),
    ],
)
async def test_ac_4_3_4_3_other_reason_keeps_actions_block(_test_db, outcome, reason):
    """AC-4.3.4.3: последняя причина закрытия — не handoff/paused (лимит ходов,
    таймауты, мягкий лимит, нет отчёта) — прежний раздел последних действий."""
    eng = create_async_engine(URL)
    try:
        code, agent, tid = await _mk_task(eng)
        run1 = await _mk_run(eng, tid, agent, mark="обрыв")
        await _close_run(eng, run1, outcome, reason)

        ctx = await _context(eng, tid, code, agent)
        assert ACT_TITLE in ctx
        assert "правка блока обрыв" in ctx
        assert DOC_TITLE not in ctx
    finally:
        await eng.dispose()


async def test_ac_4_3_4_4_document_of_20000_chars_whole(_test_db, tmp_path):
    """AC-4.3.4.4: документ ровно 20000 знаков входит в контекст целиком —
    усечения со стороны контекста нет (лимит записи §4.3.3 контекст не повторяет)."""
    eng = create_async_engine(URL)
    try:
        code, agent, tid = await _mk_task(eng)
        run1 = await _mk_run(eng, tid, agent, stop=True)
        await _close_run(eng, run1, "interrupted", "handoff", stopped=True)
        long_doc = "А" * 20000
        await _add_artifact(eng, tid, agent, long_doc)

        ctx = await _context(eng, tid, code, agent)
        # ровно 20000 знаков встык за заголовком секции — без усечения контекстом
        assert f"{DOC_TITLE}\n\n{long_doc}" in ctx
        assert "…[сокращено]…" not in ctx
    finally:
        await eng.dispose()


async def test_ac_4_3_4_5_latest_document_version_in_context(_test_db, tmp_path):
    """AC-4.3.4.5: две версии записи handoff — в контексте текст ПОСЛЕДНЕЙ."""
    eng = create_async_engine(URL)
    try:
        code, agent, tid = await _mk_task(eng)
        run1 = await _mk_run(eng, tid, agent, stop=True)
        await _close_run(eng, run1, "interrupted", "handoff", stopped=True)
        await _add_artifact(eng, tid, agent, "Текст первой версии — устарел", version=1)
        await _add_artifact(eng, tid, agent, "Текст второй версии — актуальный", version=2)

        ctx = await _context(eng, tid, code, agent)
        # последняя версия — в секции §4.3.4; старой версии в контексте нет
        assert f"{DOC_TITLE}\n\nТекст второй версии — актуальный" in ctx
        assert "Текст первой версии" not in ctx
    finally:
        await eng.dispose()


async def test_ac_4_3_4_6_later_other_run_hides_stop_document(_test_db, tmp_path):
    """AC-4.3.4.6: после остановки был прогон, закрытый иначе — документ
    остановки в контекст НЕ входит: решает последний прогон, а не последний
    документ; блок действий собирается из хвоста именно последнего прогона."""
    eng = create_async_engine(URL)
    try:
        code, agent, tid = await _mk_task(eng)
        run1 = await _mk_run(eng, tid, agent, stop=True, mark="остановленный")
        await _close_run(eng, run1, "interrupted", "handoff", stopped=True, age_minutes=120)
        await _add_artifact(eng, tid, agent, "Документ остановки — не для контекста")
        # более свежий прогон, закрытый иначе (лимит ходов)
        run2 = await _mk_run(eng, tid, agent, mark="последний")
        await _close_run(eng, run2, "failed", "turns_limit")

        ctx = await _context(eng, tid, code, agent)
        assert DOC_TITLE not in ctx
        assert "Документ остановки" not in ctx  # и через секцию, и мимо неё
        assert "### Отчёт handoff" not in ctx
        assert ACT_TITLE in ctx
        assert "правка блока последний" in ctx  # хвост ПОСЛЕДНЕГО прогона
        assert "правка блока остановленный" not in ctx
    finally:
        await eng.dispose()
