"""Волна «Конвейер без тупиков» (решения владельца 22.12, разбор AH-374):

- честная схема submit_report: обязательны только status/summary_md;
- предохранитель сдачи: та же ошибка дважды — резервный JSON-канал, не ретрай;
- пустая proposed_transition ({}, null) = «без перехода»; auto-ребро принимает
  отчёт (поле игнорируется, исполняет автозеркало);
- verify_claims отвечает списком skipped вместо молчаливого пустого результата;
- ask_person не блокирует работу (вопрос на карточке, продолжай по recommended);
- вопросы переживают конец прогона (не cancelled, срок продлевается);
- ревизор ПСИ видит маркеры с пояснением подстановки (не «невоспроизводим»);
- дедуп комментариев отчёта и паспорт этапа в хронике;
- документные стадии (qa_ready/psi_review) получают пороги миграции ×scale.
"""

from __future__ import annotations

import dataclasses
import json

import sqlalchemy as sa
from repository.models import Checklist, ChecklistItem, Task, User

from daemon.config import load_daemon_settings, watermark_thresholds
from daemon.questions import open_question
from daemon.runner.agent_runner import RunRequest
from daemon.runner.ask_tool import ask_person_impl
from daemon.runner.harness_tools import (
    attach_harness,
    submit_report_impl,
    verify_claims_impl,
)
from daemon.runner.report_contract import RunReport
from daemon.scheduler.live_tools import validate_report_factory
from tests.daemon.appeal_samples import QUESTION
from tests.daemon.test_heartbeat_retry import _maker, _ready_task

# --- схема submit_report: честные обязательные поля --------------------------


@dataclasses.dataclass
class _Opts:
    cwd: str | None = None
    allowed_tools: list | None = None
    permission_mode: str = "acceptEdits"
    max_turns: int = 10
    mcp_servers: dict | None = None
    hooks: dict | None = None


class _Matcher:
    def __init__(self, matcher=None, hooks=None, timeout=None):
        self.matcher = matcher
        self.hooks = hooks or []
        self.timeout = timeout


class _FakeSDK:
    ClaudeAgentOptions = _Opts
    HookMatcher = _Matcher
    captured_schemas: dict = {}

    @staticmethod
    def tool(name, description, schema):
        def deco(fn):
            fn.__tool_name__ = name
            _FakeSDK.captured_schemas[name] = (description, schema)
            return fn

        return deco

    @staticmethod
    def create_sdk_mcp_server(name, tools):
        return {"name": name, "tools": tools}


def _req(**kw) -> RunRequest:
    return RunRequest(task_code="AH-WAVE", context_md="c", **kw)


async def _noop_event(kind, text=None, data=None) -> None:
    pass


async def test_submit_report_schema_requires_only_status_and_summary():
    async def validate(payload):
        return {"ok": True}

    req = _req(validate_report=validate)
    options = _Opts()
    attach_harness(_FakeSDK(), req, options, {"mcp_servers", "allowed_tools"})
    _desc, schema = _FakeSDK.captured_schemas["submit_report"]
    # SDK пропускает полную JSON-Schema как есть (type+properties → passthrough)
    assert schema["type"] == "object" and "properties" in schema
    assert sorted(schema["required"]) == ["status", "summary_md"]
    assert "proposed_transition" in schema["properties"]
    assert "blocked_reason" in schema["properties"]
    body = json.dumps(schema["properties"]["proposed_transition"], ensure_ascii=False)
    assert "null" in body  # пустая форма легальна на уровне схемы


async def test_submit_report_breaker_directs_to_reserve_after_repeat():
    async def validate(payload):
        return {"ok": False, "error": "та же ошибка"}

    events: list[str] = []

    async def on_event(kind, text=None, data=None):
        events.append(kind)

    req = _req(validate_report=validate, on_event=on_event)
    impl = submit_report_impl(req)

    first = json.loads(
        (await impl({"status": "success", "summary_md": "итог"}))["content"][0]["text"]
    )
    second = json.loads(
        (await impl({"status": "success", "summary_md": "итог"}))["content"][0]["text"]
    )
    assert first.get("reserve") == ""
    assert "ПОВТОРНЫЙ ОТКАЗ" in second.get("reserve", "")
    assert "ПОСЛЕДНЕЙ строкой" in second.get("reserve", "")
    assert "system" in events  # событие предохранителя ушло в лог прогона


async def test_validate_report_empty_transition_is_legal():
    # {}, null, {"to": null} = «без перехода» — легальный отчёт без обращений к БД
    validate = validate_report_factory(
        None, "00000000-0000-0000-0000-000000000000", None, "qa_ready"
    )
    for pt in (None, {}, {"to": None}, {"to": ""}):
        verdict = await validate(
            {
                "status": "success",
                "summary_md": "s",
                "comments": ["итог этапа"],
                "proposed_transition": pt,
            }
        )
        assert verdict == {"ok": True}


async def test_verify_claims_reports_skipped_instead_of_silence():
    req = _req(on_event=_noop_event)
    impl = verify_claims_impl(req)
    out = json.loads(
        (
            await impl(
                {
                    "claims": [
                        "строковая заявка без формата",
                        {"evidence": ["x.py:1"]},  # объект без text
                        {"text": "нормальная заявка", "evidence": []},
                    ]
                }
            )
        )["content"][0]["text"]
    )
    assert len(out["skipped"]) == 2
    assert out["skipped"][0]["position"] == 0
    assert "формата" in out["note"]
    assert len(out["results"]) == 1


# --- ask_person: неблокирующий вопрос ----------------------------------------


async def test_ask_person_nonblocking_returns_immediately():
    async def ask_person(question, choices=None):
        return {"answered": False, "status": "open", "answer": None}

    req = _req(on_event=_noop_event, ask_person=ask_person)
    impl = ask_person_impl(req)
    out = json.loads(
        (
            await impl(
                {
                    "question": QUESTION,
                    "choices": ["Порт 8080", "Порт 8088"],
                    "recommended": "Порт 8080",
                }
            )
        )["content"][0]["text"]
    )
    assert out["answered"] is False
    assert "рекомендованному сценарию" in out["note"]
    assert "Порт 8080" in out["note"]  # recommended подставлен в директиву

    # легаси-ответ (колбэк дождался человека) проходит как есть
    async def ask_person_answered(question, choices=None):
        return {"answered": True, "answer": "ок"}

    req2 = _req(on_event=_noop_event, ask_person=ask_person_answered)
    out2 = json.loads((await ask_person_impl(req2)({"question": QUESTION}))["content"][0]["text"])
    assert out2["answered"] is True and out2["answer"] == "ок"


# --- open_question: неблокирующий режим --------------------------------------


async def test_open_question_nonblocking_writes_and_returns(_test_db):
    agent_id, code = await _ready_task(_test_db, status="in_progress")
    maker = _maker(_test_db)
    async with maker() as s:
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        task_id = task.id
    result = await open_question(
        maker,
        task_id=task_id,
        run_id=None,
        agent_id=agent_id,
        question="Куда писать выгрузку?",
        choices=["в S3", "в БД"],
        wait_minutes=0.01,
        task_code=code,
        blocking=False,
    )
    assert result["answered"] is False and result["status"] == "open"
    async with maker() as s:
        row = (await s.execute(sa.text("SELECT status, expires_at FROM task_question"))).first()
        assert row[0] == "open" and row[1] is not None


# --- ревизия ПСИ: маркеры с пояснением ---------------------------------------


async def test_psi_review_bundle_explains_markers(session, actor_id):
    from usecase.task.context_bundle import _psi_review_bundle

    task_row = (
        await session.execute(
            sa.text(
                "INSERT INTO task (id, project_id, code, task_type_id, title, description_md, "
                "status_key, flow_version_id, priority, author_id) "
                "SELECT gen_random_uuid(), p.id, 'AH-PSIM', t.id, 'Т', '', 'psi_review', "
                "fv.id, 'medium', u.id FROM project p, task_type t, flow_version fv, "
                "\"user\" u WHERE p.mnemonic='AH' AND t.key='story' AND "
                "fv.task_type_id = t.id AND fv.is_current AND u.name='Алексей' "
                "LIMIT 1 RETURNING id"
            )
        )
    ).scalar_one()
    task = await session.get(Task, task_row)
    chk = Checklist(task_id=task.id, kind="psi")
    session.add(chk)
    await session.flush()
    session.add(
        ChecklistItem(
            checklist_id=chk.id,
            position=1,
            kind="heading",
            text="Г1. Подготовка",
            status="todo",
        )
    )
    session.add(
        ChecklistItem(
            checklist_id=chk.id,
            position=2,
            kind="item",
            text="П.1 [в клоне — агент] Откройте <ФЕ-КЛОНА>, код карточки <КОД> записан",
            psi_expected="Доска открылась для <КОД>",
            status="todo",
        )
    )
    await session.commit()

    bundle = await _psi_review_bundle(session, task)
    assert "значение подставится при прогоне" in bundle
    assert "<ФЕ-КЛОНА>" not in bundle  # голых заглушек ревизор больше не видит
    assert "«ФЕ-КЛОНА»" in bundle
    assert "ОТКУДА значение возьмётся" in bundle  # конвенция объявлена в промте
    # в БД текст пункта не тронут
    item = (
        (await session.execute(sa.select(ChecklistItem).where(ChecklistItem.kind == "item")))
        .scalars()
        .first()
    )
    assert "<ФЕ-КЛОНА>" in item.text


# --- отчёты: дедуп комментариев и паспорт этапа ------------------------------


async def test_report_comments_dedup_and_stage_passport(_test_db, actor_id):
    from daemon.runner.reservation import reserve_task
    from daemon.scheduler.scheduler import Daemon

    maker = _maker(_test_db)

    class _D(Daemon):
        def __init__(self, m):
            super().__init__(m, runner=None)

    daemon = _D(maker)
    agent_id, code = await _ready_task(_test_db, status="in_progress")
    async with maker() as s:
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        agent = await s.get(User, agent_id)
        run_id = await reserve_task(s, task.id, agent_id, task.status_key)
        # токены прогона: паспорт должен их увидеть
        await s.execute(
            sa.text(
                "UPDATE task_run SET input_tokens=100, output_tokens=50, cache_tokens=850, "
                "started_at=now() - interval '5 minutes' WHERE id = :r"
            ),
            {"r": str(run_id)},
        )
        await s.commit()
        cfg = await load_daemon_settings(s)

        report = RunReport(
            status="success",
            summary_md="этап закрыт",
            comments=["Итог: всё проверено, дальше ревью."],
        )
        await daemon._apply_report(s, task, agent, report, cfg, run_id)
        await s.commit()

        # повторное применение того же отчёта (ретрай проводки) — дубля не даёт
        task2 = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        await daemon._apply_report(s, task2, agent, report, cfg, run_id)
        await s.commit()

        comments = (
            (
                await s.execute(
                    sa.text("SELECT body FROM task_comment WHERE author_id = :a AND body = :b"),
                    {"a": agent_id, "b": "Итог: всё проверено, дальше ревью."},
                )
            )
            .scalars()
            .all()
        )
        assert len(comments) == 1  # дедуп: дубля нет

        passport = (
            (
                await s.execute(
                    sa.text(
                        "SELECT message FROM chronicle WHERE task_id = :t AND "
                        "message LIKE 'Паспорт этапа:%'"
                    ),
                    {"t": str(task.id)},
                )
            )
            .scalars()
            .all()
        )
        assert passport, "паспорт этапа не записан"
        assert "1000" in passport[0]  # 100 вход + 50 выход + 850 кэш
        assert "мин" in passport[0]


# --- watermark: документные стадии получают увеличенные пороги ----------------


def test_doc_stage_watermark_scale_applied():
    cfg = {
        "daemon.context_handoff_tokens": "1000",
        "daemon.context_hard_stop_tokens": "1500",
        "daemon.grace_migration_turns": "5",
        "daemon.watermark_doc_scale": "1.5",
    }
    plain = watermark_thresholds(cfg, "in_progress")
    assert (plain["handoff"], plain["hard"]) == (1000, 1500)
    doc = watermark_thresholds(cfg, "qa_ready")
    assert (doc["handoff"], doc["hard"]) == (1500, 2250)
    doc2 = watermark_thresholds(cfg, "psi_review")
    assert (doc2["handoff"], doc2["hard"]) == (1500, 2250)
    # мусор в настройке не роняет расчёт
    bad = watermark_thresholds({**cfg, "daemon.watermark_doc_scale": "abc"}, "qa_ready")
    assert (bad["handoff"], bad["hard"]) == (1500, 2250)
