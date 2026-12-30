"""Обращение агента к человеку — блокировка и вопрос (30.12.2026).

Владелец: причины блокировок и вопросы агентов были непонятны системному
аналитику — номера строк, коды проверок, регулярки, хеши; без «что случилось /
что нужно от вас / к чему приведёт вариант». Агент AH-493 ждал AH-490, но связь
не поставил — блок никто бы не снял."""

from __future__ import annotations

import json
import uuid

import pytest
import sqlalchemy as sa
from domain.model import appeal
from repository.models import TaskRelation, User
from sqlalchemy.ext.asyncio import async_sessionmaker

from daemon.runner.agent_runner import RunRequest
from daemon.runner.ask_tool import ask_person_impl
from daemon.scheduler.live_tools import validate_report_factory
from tests.daemon.appeal_samples import APPEAL, DECISION, QUESTION
from tests.daemon.test_wave2_flow_resume_contract import _mk_task

# --- формат: разделы и жаргон ---------------------------------------------------


def test_sections_multiline_and_inline():
    multi = "**Что случилось.** a\n**Корень:** b\n**Технические детали.** x.py:1"
    assert set(appeal.sections(multi)) == {"", appeal.SITUATION, appeal.ROOT, appeal.DETAILS}
    assert set(appeal.sections(APPEAL)) >= set(appeal.BLOCK_SECTIONS)
    assert appeal.appeal_problems(APPEAL, appeal.BLOCK_SECTIONS) == []
    assert appeal.appeal_problems(QUESTION, appeal.QUESTION_SECTIONS) == []


@pytest.mark.parametrize(
    "fragment",
    [
        "settings.spec.ts:59",
        "коммит 302213b",
        "/ожид/i",
        "blocked_by",
        "acc-func-489-settings",
        "U-f7434861",
        "makeFixtures()",
        "гонка в .fn",
    ],
)
def test_jargon_found_in_human_part(fragment):
    assert appeal.jargon(f"Проверка упала: {fragment} — разберитесь")


def test_ordinary_text_is_not_jargon():
    text = (
        "Доска и карточка задачи AH-490 по прототипу: e2e-тесты и fast-path, API трекера, "
        "модель GLM, расхождение 1.5%, т.е. экран не совпал. Проект Vitrina на паузе."
    )
    assert appeal.jargon(text) == []


def test_jargon_allowed_only_in_details():
    text = APPEAL + " **Технические детали.** settings.spec.ts:59, /ожид/i, 302213b"
    assert appeal.appeal_problems(text, appeal.BLOCK_SECTIONS) == []
    leaked = APPEAL.replace("стенд закрыт для агентов", "стенд закрыт (stand_gate)")
    assert any("жаргон" in p for p in appeal.appeal_problems(leaked, appeal.BLOCK_SECTIONS))


def test_reason_short_and_plain():
    assert appeal.reason_problems("Тесты противоречат прототипу — нужно решение.") == []
    assert appeal.reason_problems("x" * 301)
    assert appeal.reason_problems("Падает acc-func-489-settings")


def test_choices_rules():
    assert appeal.choices_problems(["Вернуть тесты", "Снять тесты"], "1") == []
    assert appeal.choices_problems(["Вернуть тесты", "Снять тесты"], "Снять тесты") == []
    assert appeal.choices_problems(["Одно"], None)
    assert appeal.choices_problems(["a" * 121, "b"], None)
    assert appeal.choices_problems(["a", "b"], "c")


def test_plural_ru():
    forms = ("прогон", "прогона", "прогонов")
    assert [appeal.plural_ru(n, *forms) for n in (1, 2, 5, 11, 21, 22)] == [
        "1 прогон",
        "2 прогона",
        "5 прогонов",
        "11 прогонов",
        "21 прогон",
        "22 прогона",
    ]


# --- блокировка: обращение и связи ----------------------------------------------


async def _validator(session, code: str):
    task = await _mk_task(session, code, status="in_progress")
    dev = (await session.execute(sa.select(User).where(User.name == "Разработчик"))).scalar_one()
    maker = async_sessionmaker(session.bind, expire_on_commit=False)
    return task, validate_report_factory(maker, task.id, dev.id, "in_progress")


def _blocked(comment: str, **extra) -> dict:
    return {
        "status": "blocked",
        "summary_md": "стоп",
        "blocked_reason": "Нет доступа к стенду — нужен доступ.",
        "comments": [comment],
        **DECISION,
        **extra,
    }


async def test_free_form_block_comment_rejected_with_template(session):
    _task, validate = await _validator(session, "AH-9101")
    verdict = await validate(_blocked("Упёрся в стенд, нужен токен."))
    assert verdict["ok"] is False
    assert "нет разделов" in verdict["error"] and "**Что случилось.**" in verdict["error"]
    assert (await validate(_blocked(APPEAL)))["ok"] is True


async def test_block_mentioning_open_task_needs_link(session):
    task, validate = await _validator(session, "AH-9102")
    other = await _mk_task(session, "AH-9103", status="in_progress")
    waiting = APPEAL.replace("Выдать доступ к стенду.", "Дождаться вливания AH-9103.")
    verdict = await validate(_blocked(waiting))
    assert verdict["ok"] is False
    assert "AH-9103" in verdict["error"] and "relations_updates" in verdict["error"]

    linked = _blocked(waiting, relations_updates=[{"task_code": "AH-9103", "kind": "blocked_by"}])
    assert (await validate(linked))["ok"] is True

    session.add(
        TaskRelation(id=uuid.uuid4(), from_task=task.id, to_task=other.id, kind="blocked_by")
    )
    await session.commit()
    assert (await validate(_blocked(waiting)))["ok"] is True


async def test_mention_in_details_or_closed_task_is_free(session):
    _task, validate = await _validator(session, "AH-9104")
    await _mk_task(session, "AH-9105", status="in_progress")
    await _mk_task(session, "AH-9106", status="done")
    in_details = APPEAL + " **Технические детали.** краснота в зоне AH-9105"
    assert (await validate(_blocked(in_details)))["ok"] is True
    closed = APPEAL.replace("стенд закрыт для агентов", "так решила задача AH-9106")
    assert (await validate(_blocked(closed)))["ok"] is True


# --- вопрос человеку -------------------------------------------------------------


def _ask_req(asked: list) -> RunRequest:
    async def ask_person(question, choices=None):
        asked.append((question, choices))
        return {"answered": False, "status": "open", "answer": None}

    async def on_event(kind, text=None, data=None):
        pass

    return RunRequest(task_code="AH-Q", context_md="", ask_person=ask_person, on_event=on_event)


def _out(result: dict) -> dict:
    return json.loads(result["content"][0]["text"])


async def test_bad_question_returned_once_then_posted():
    asked: list = []
    tool = ask_person_impl(_ask_req(asked))
    first = _out(await tool({"question": "Падает acc-func-489-settings — что делать?"}))
    assert first["ok"] is False and "**Варианты.**" in first["error"] and asked == []
    second = _out(await tool({"question": "Падает acc-func-489-settings — что делать?"}))
    assert second.get("answered") is False and len(asked) == 1, "вопрос не теряется"


async def test_good_question_posted_with_short_choices():
    asked: list = []
    tool = ask_person_impl(_ask_req(asked))
    out = _out(
        await tool(
            {"question": QUESTION, "choices": ["Порт 8080", "Порт 8088"], "recommended": "1"}
        )
    )
    assert out.get("answered") is False
    assert asked == [(QUESTION, ["Порт 8080", "Порт 8088"])]


async def test_long_choice_rejected_not_truncated():
    asked: list = []
    tool = ask_person_impl(_ask_req(asked))
    out = _out(await tool({"question": QUESTION, "choices": ["Порт 8080 " * 20, "Порт 8088"]}))
    assert out["ok"] is False and "120" in out["error"] and asked == []
