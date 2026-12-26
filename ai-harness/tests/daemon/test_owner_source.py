"""«Решение владельца» — только со ссылкой на источник (СТ FNR-22 4.1.4).

Инцидент AH-387: шаг сессии «шрифты не подключать» (капсула v11) через десять
сессий стал «решением владельца v11» и попал в комментарий кода.
"""

from __future__ import annotations

import pytest
import sqlalchemy as sa
from repository.models import Task, TaskComment, TaskQuestion, ToolArtifact, User
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import async_sessionmaker

from daemon.scheduler.handoff import build_capsule_md
from daemon.scheduler.live_tools import validate_report_factory
from daemon.scheduler.owner_source import check_owner_sources, find_claims
from daemon.scheduler.usage_tools import UsageMixin

SPEC = "## Решения владельца — не нарушать\n\n- Отступы только из шкалы 4/8/12/16/24/32/48."


def _capsule(**over) -> dict:
    base = {
        "goal_and_constraints": "Карточка задачи по прототипу",
        "done_and_verified": "вкладки перенесены, vitest зелёный",
        "next_step": "tk-card.css:120 — sticky вкладок",
        "pitfalls_and_dead_ends": "symlink .claude мешает merge",
        "workspace_state": "task/AH-902 чистый",
    }
    base.update(over)
    return base


async def _family(session) -> tuple[Task, Task, User, User]:
    """История AH-901 (постановка SPEC) и ребёнок AH-902; человек и агент."""
    human = (await session.execute(sa.select(User).where(User.name == "Алексей"))).scalar_one()
    agent = (
        await session.execute(
            pg_insert(User)
            .values(name="Разработчик", user_type="agent")
            .on_conflict_do_update(index_elements=["name"], set_={"user_type": "agent"})
            .returning(User)
        )
    ).scalar_one()
    for code, type_key, story_code, spec in (
        ("AH-901", "story", None, SPEC),
        ("AH-902", "common_task", "AH-901", "Карточка задачи"),
    ):
        await session.execute(
            sa.text(
                "INSERT INTO task (id, project_id, code, task_type_id, title, description_md, "
                "status_key, flow_version_id, priority, author_id, story_id) "
                "SELECT gen_random_uuid(), p.id, :code, t.id, :code, :spec, 'in_progress', "
                "fv.id, 'medium', u.id, (SELECT id FROM task WHERE code = :story) "
                'FROM project p, task_type t, flow_version fv, "user" u '
                "WHERE p.mnemonic='AH' AND t.key=:tk AND fv.task_type_id = t.id "
                "AND fv.is_current AND u.name='Алексей'"
            ),
            {"code": code, "tk": type_key, "story": story_code, "spec": spec},
        )
    await session.commit()
    story = (await session.execute(sa.select(Task).where(Task.code == "AH-901"))).scalar_one()
    child = (await session.execute(sa.select(Task).where(Task.code == "AH-902"))).scalar_one()
    return story, child, human, agent


@pytest.mark.parametrize(
    "line",
    [
        "решение владельца: шрифты не подключать",
        "Шрифты не подключаем по решению владельца",
        "так сделано решением владельца",
        "Решения владельца соблюдены",
        "владелец решил оставить старую шапку",
        "Владелец 22.12 запретил звать человека",
        "по указанию владельца шапка без тумблера",
        "это разрешено владельцем",
        "owner decided to keep fonts off",
    ],
)
def test_markers_detected_in_case_forms(line):
    claims = find_claims(line)
    assert len(claims) == 1 and claims[0][1] == []


@pytest.mark.parametrize(
    "line",
    [
        "автовыбор агента, вопрос question:ab12cd34",
        "это автовыбор агента, а не решение владельца",
        "## Решения владельца — не нарушать",
        "владелец проекта — AI Harness",
        "решение сессии: шрифты пока системные (Golos в бандле не найден)",
    ],
)
def test_non_claims_ignored(line):
    assert find_claims(line) == []


def test_refs_parsed():
    ((line, refs),) = find_claims(
        "решение владельца (постановка AH-901 v3 §Решения, comment:AB12cd34, канон: qa-methodology)"
    )
    kinds = {r[0] for r in refs}
    assert kinds == {"spec", "comment", "canon"}
    assert ("spec", "3", "AH-901") in refs and ("comment", "ab12cd34", None) in refs


async def test_capsule_owner_decision_without_source_rejected(session, _test_db):
    """AC-4.1.4.1: воспроизведение AH-387 — капсула отклонена, не сохранена."""
    _story, child, _human, agent = await _family(session)
    saved: list[str] = []

    class _Daemon(UsageMixin):
        _maker = async_sessionmaker(_test_db, expire_on_commit=False)

        async def _save_handoff_document(self, s, task, text, agent_id):
            saved.append(text)
            return None, 1, None

    save = _Daemon()._save_handoff_factory(child, agent.id)
    sections = _capsule(pitfalls_and_dead_ends="решение владельца: шрифты не подключать")
    with pytest.raises(ValueError) as err:
        await save(sections)
    assert "без источника" in str(err.value) and "comment:<id>" in str(err.value)
    assert len(str(err.value)) <= 600, "инструмент режет текст отказа до 600"
    assert saved == []


async def test_comment_source_verified(session):
    """AC-4.1.4.2: комментарий человека — принят; чужой id или агент — отказ."""
    story, child, human, agent = await _family(session)
    c_h = TaskComment(task_id=story.id, author_id=human.id, body="шрифты пока не грузим")
    c_a = TaskComment(task_id=child.id, author_id=agent.id, body="решил сам")
    session.add_all([c_h, c_a])
    await session.commit()
    ok = f"решение владельца: шрифты не подключать (comment:{str(c_h.id)[:8]})"
    assert await check_owner_sources(session, child, {"отчёт": ok}) == []
    bad_agent = f"решение владельца: шрифты не подключать (comment:{str(c_a.id)[:8]})"
    errs = await check_owner_sources(session, child, {"отчёт": bad_agent})
    assert errs and "не человек" in errs[0]
    ghost = "решение владельца: шрифты не подключать (comment:00000000)"
    errs = await check_owner_sources(session, child, {"отчёт": ghost})
    assert errs and "не найден" in errs[0]


async def test_question_answer_and_autopick(session):
    """Ответ человека — источник; вопрос без ответа — автовыбор, не решение."""
    _story, child, human, _agent = await _family(session)
    q_open = TaskQuestion(task_id=child.id, question="Подключать Golos?", status="open")
    q_ans = TaskQuestion(
        task_id=child.id,
        question="Подключать Golos?",
        status="answered",
        answer="Нет, пока системные",
        answered_by=human.id,
    )
    session.add_all([q_open, q_ans])
    await session.commit()
    ok = f"по решению владельца шрифты системные (question:{str(q_ans.id)[:8]})"
    assert await check_owner_sources(session, child, {"капсула": ok}) == []
    auto = f"по решению владельца шрифты системные (question:{str(q_open.id)[:8]})"
    errs = await check_owner_sources(session, child, {"капсула": auto})
    assert errs and "автовыбор агента" in errs[0]


async def test_spec_version_quote_and_canon(session):
    story, child, _human, _agent = await _family(session)
    assert (
        await check_owner_sources(
            session,
            child,
            {"t": "решение владельца: шкала отступов (постановка AH-901 v1 §Решения)"},
        )
        == []
    )
    errs = await check_owner_sources(
        session, child, {"t": "решение владельца: шкала отступов (постановка v7)"}
    )
    assert errs and "версии v1…v1" in errs[0]
    # пересказ (другие знаки) — не цитата; дословная строка постановки — источник она сама
    quote = "Решения владельца — не нарушать: отступы только из шкалы 4/8/12/16/24/32/48."
    assert await check_owner_sources(session, child, {"t": SPEC + "\n" + quote}) != []
    assert (
        await check_owner_sources(session, child, {"t": "**Решения владельца — не нарушать**"})
        == []
    )
    session.add(
        ToolArtifact(kind="skill", name="fnr22-canon-test", rel_path="x", content_hash="0" * 64)
    )
    await session.commit()
    try:
        ok = "решение владельца 22.12: не звать человека (канон:fnr22-canon-test)"
        assert await check_owner_sources(session, child, {"t": ok}) == []
        errs = await check_owner_sources(
            session, child, {"t": "решение владельца 22.12 (канон:нет-такого)"}
        )
        assert errs and "нет в реестре" in errs[0]
    finally:
        await session.execute(
            sa.delete(ToolArtifact).where(ToolArtifact.name == "fnr22-canon-test")
        )
        await session.commit()


def test_capsule_decisions_section():
    """AC-4.1.4.3: раздельные подрубрики; строка владельца без источника — отказ."""
    md = build_capsule_md(
        _capsule(
            decisions={
                "owner": "- шкала отступов 4/8/12 (постановка v1 §Решения)",
                "session": "- шрифты системные: Golos в бандле не найден",
            }
        )
    )
    assert "## Решения" in md
    assert md.index("### Владельца (с источником)") < md.index("### Сессии (обоснование)")
    with pytest.raises(ValueError) as err:
        build_capsule_md(_capsule(decisions={"owner": "- шрифты не подключать"}))
    assert "decisions.owner" in str(err.value)
    with pytest.raises(ValueError):
        build_capsule_md(_capsule(decisions={"session": "x" * 1001}))


async def test_report_validation_rejects_and_accepts(session, _test_db):
    story, child, human, agent = await _family(session)
    c = TaskComment(task_id=child.id, author_id=human.id, body="ок, без шрифтов")
    session.add(c)
    await session.commit()
    maker = async_sessionmaker(_test_db, expire_on_commit=False)
    validate = validate_report_factory(maker, child.id, agent.id, "in_progress")
    base = {"status": "success", "summary_md": "Карточка готова"}
    bad = await validate({**base, "comments": ["Шрифты не подключал — решение владельца."]})
    assert bad["ok"] is False and "без проверяемого источника" in bad["error"]
    assert bad.get("semantic") is True
    good = await validate(
        {
            **base,
            "comments": [f"Шрифты не подключал — решение владельца (comment:{str(c.id)[:8]})."],
        }
    )
    assert good["ok"] is True
    # без БД — проверяется только форма
    offline = validate_report_factory(None, child.id, agent.id, "in_progress")
    assert (await offline({**base, "comments": ["решение владельца: так"]}))["ok"] is False


BAD_COMMENT = "Шрифты не подключал — решение владельца."


async def test_fallback_report_checked_like_tool(session):
    """Резервный JSON-канал не обходит правило источника: отчёт мимо
    submit_report проверяется при применении; принятый инструментом — нет."""
    from daemon.runner.report_contract import RunReport
    from daemon.scheduler.owner_source import fallback_report_error

    _story, child, human, _agent = await _family(session)
    report = RunReport(status="success", summary_md="готово", comments=[BAD_COMMENT])
    assert "без проверяемого источника" in (await fallback_report_error(session, child, report))
    report.via_tool = True
    assert await fallback_report_error(session, child, report) is None
    c = TaskComment(task_id=child.id, author_id=human.id, body="ок, без шрифтов")
    session.add(c)
    await session.commit()
    sourced = f"Шрифты не подключал — решение владельца (comment:{str(c.id)[:8]})."
    good = RunReport(status="success", summary_md="готово", comments=[sourced])
    assert await fallback_report_error(session, child, good) is None


async def test_apply_report_drops_fallback_transition_without_source(session, _test_db):
    """Отчёт резервного канала с «решением владельца» без источника: переход не
    применяется, причина — в хронике (как отказ гейта); остальное применяется."""
    from repository.models import Chronicle

    from daemon.runner.report_contract import RunReport
    from daemon.scheduler.scheduler import Daemon

    _story, child, _human, agent = await _family(session)
    maker = async_sessionmaker(_test_db, expire_on_commit=False)
    daemon = Daemon(maker, runner=None)
    seen: dict = {}

    async def _txn(s, task, agent_, report, cfg, run_id=None):
        seen["transition"] = report.proposed_transition
        return False

    daemon._apply_report_txn = _txn
    report = RunReport(
        status="success",
        summary_md="готово",
        comments=[BAD_COMMENT],
        proposed_transition={"to": "in_review", "reason": "сделано"},
    )
    async with maker() as s:
        await daemon._apply_report(s, child, agent, report, {}, None)
        notes = (
            (await s.execute(sa.select(Chronicle.message).where(Chronicle.task_id == child.id)))
            .scalars()
            .all()
        )
    assert seen["transition"] is None
    assert any("резервный канал" in n and "без проверяемого источника" in n for n in notes)


async def test_submit_valve_semantic_hint_then_reserve(session, _test_db):
    """Смысловой отказ: подсказка «резервный канал проверяется теми же
    правилами»; повтор — предохранитель всё равно ограничивает круг сдачи."""
    import json

    from daemon.runner.agent_runner import RunRequest
    from daemon.runner.harness_tools import submit_report_impl

    _story, child, _human, agent = await _family(session)
    maker = async_sessionmaker(_test_db, expire_on_commit=False)
    req = RunRequest(
        task_code=child.code,
        context_md="контекст",
        validate_report=validate_report_factory(maker, child.id, agent.id, "in_progress"),
    )
    submit = submit_report_impl(req)
    payload = {"status": "success", "summary_md": "готово", "comments": [BAD_COMMENT]}
    first = json.loads((await submit(payload))["content"][0]["text"])
    assert first["ok"] is False
    assert "теми же правилами" in first["reserve"] and "ПОВТОРНЫЙ" not in first["reserve"]
    second = json.loads((await submit(payload))["content"][0]["text"])
    assert "ПОВТОРНЫЙ ОТКАЗ" in second["reserve"] and "теми же правилами" in second["reserve"]
