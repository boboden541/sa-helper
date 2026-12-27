"""Пакет «конвейер без владельца» (решение владельца 25.12.2026, ночь AH-384).

Автономия: ASK-команды не ждут человека, своя зона задачи свободна, тишина
модели и гонка подготовки не тратят попытку, причина блока — по-человечески.
Сессии: стоп-кран окна контекста — не «остановка человеком», коммит и капсула
разрешены; пороги — от окна модели. Постановка: полнота ребёнка проверяется,
порядок детей — связями depends_on."""

from __future__ import annotations

import json

import sqlalchemy as sa
from domain.model.task_spec import check_task_spec
from domain.verification.command_policy import (
    ALLOW,
    ASK,
    REFUSE,
    decide_with_policy,
    policy_from_settings,
)
from repository.models import Task, TaskRelation

from daemon.config import watermark_thresholds
from daemon.runner.agent_runner import RunRequest
from daemon.runner.harness_tools import (
    _migration_allowed,
    bash_hook,
    migration_stop_instruction,
    stop_hook,
)
from daemon.scheduler.block_reason import exhausted_reason
from daemon.scheduler.helpers import ATTEMPT_FREE_OUTCOMES
from tests.daemon.test_create_tasks_tool import _create_tasks_cb, _tool
from tests.daemon.test_heartbeat_retry import _maker
from tests.daemon.test_report_tasks_create import _ready_story

ZONES = ("/app/host-home/p/.harness/plans/AH-9", "/app/host-home/p/.harness/worktrees/AH-9")


# --- политика команд: своя зона и «не ждать человека» -----------------------


def test_rm_in_own_zone_is_allowed_outside_asks():
    pol = policy_from_settings({}, task_code="AH-9", own_zones=ZONES)
    assert (
        decide_with_policy("rm -rf /app/host-home/p/.harness/plans/AH-9/e2e-fixtures", pol)[0]
        == ALLOW
    )
    assert (
        decide_with_policy("rm -rf /app/host-home/p/.harness/worktrees/AH-9/tmp", pol)[0] == ALLOW
    )
    # чужое досье и обход через «..» — не своя зона
    assert decide_with_policy("rm -rf /app/host-home/p/.harness/plans/AH-10", pol)[0] == ASK
    assert decide_with_policy("rm -rf /app/host-home/p/.harness/plans/AH-9/../AH-10", pol)[0] == ASK
    assert decide_with_policy("rm -rf src/legacy", pol)[0] == ASK
    # живой контур по-прежнему отказ
    assert (
        decide_with_policy("curl -X POST http://127.0.0.1:8000/api/v1/tasks -d '{}'", pol)[0]
        == REFUSE
    )


def test_policy_no_wait_default_and_interactive_opt_out():
    assert policy_from_settings({})["no_wait"] is True
    assert policy_from_settings({"daemon.command_ask_wait": "on"})["no_wait"] is False
    assert policy_from_settings({"daemon.command_policy": "interactive"})["no_wait"] is False


async def test_bash_hook_ask_is_denied_without_question():
    asked: list[str] = []

    async def command_ask(cmd):
        asked.append(cmd)
        return {"allow": True}

    pol = policy_from_settings({})
    req = RunRequest(task_code="AH-9", context_md="c", command_ask=command_ask)
    out = await bash_hook(req, pol)(
        {"tool_name": "Bash", "tool_input": {"command": "rm -rf src/x"}}
    )
    reason = out["hookSpecificOutput"]["permissionDecisionReason"]
    assert out["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert "не ждёт человека" in reason and "своей зоне" in reason
    assert asked == [], "вопрос человеку не создаётся"


# --- попытки и причина блокировки ---------------------------------------------


def test_attempt_free_outcomes_cover_environment_failures():
    assert {"timeout_idle", "timeout_start", "context_migration"} <= ATTEMPT_FREE_OUTCOMES
    assert "timeout_work" not in ATTEMPT_FREE_OUTCOMES


def test_exhausted_reason_is_human_readable():
    fails = [
        ("timeout_idle", "Таймаут прогона (ожидание ответа модели) — процесс агента остановлен"),
        (
            "runner_error",
            "(raised as a result of Query-invoked autoflush; consider using a session",
        ),
        ("timeout_idle", "Таймаут прогона (ожидание ответа модели)"),
    ]
    text = exhausted_reason(fails, "В работе", 3, 3)
    assert "«В работе»" in text and "in_progress" not in text
    assert "autoflush" not in text and "сбой запуска агента" in text
    assert "модель долго молчала, прогон остановлен (2 раза)" in text
    assert "Что сделать" in text
    assert len(text) <= 500 and not text.endswith(" ")


# --- стоп-кран окна контекста -------------------------------------------------


def test_migration_allows_commit_and_capsule_only():
    assert _migration_allowed(
        {"tool_name": "Bash", "tool_input": {"command": "git add a.ts && git commit -m wip"}}
    )
    assert _migration_allowed(
        {"tool_name": "Bash", "tool_input": {"command": "cd /w && git status"}}
    )
    assert _migration_allowed({"tool_name": "mcp__harness__save_handoff", "tool_input": {}})
    assert not _migration_allowed({"tool_name": "Read", "tool_input": {}})
    assert not _migration_allowed(
        {"tool_name": "Bash", "tool_input": {"command": "git commit -m x && npm test"}}
    )


async def test_stop_hook_context_window_is_not_human_stop():
    async def yes():
        return True

    req = RunRequest(task_code="AH-9", context_md="c", stop_requested=yes)
    req.turn_state["stop_requested"] = True
    hook = stop_hook(req)
    assert await hook({"tool_name": "Bash", "tool_input": {"command": "git commit -m wip"}}) == {}
    denied = await hook({"tool_name": "Read", "tool_input": {}})
    reason = denied["hookSpecificOutput"]["permissionDecisionReason"]
    assert "остановлена человеком" not in reason
    assert reason.endswith(migration_stop_instruction())


def test_watermark_thresholds_follow_model_window():
    cfg = {
        "daemon.context_handoff_tokens": "90000",
        "daemon.context_hard_stop_tokens": "130000",
        "daemon.context_handoff_ratio": "0.75",
        "daemon.context_hard_ratio": "0.9",
    }
    wide = watermark_thresholds(cfg, "in_progress", 200_000)
    assert (wide["handoff"], wide["hard"]) == (150_000, 180_000)
    # узкое окно: доли ниже абсолютных ключей — действует нижняя граница
    narrow = watermark_thresholds(cfg, "in_progress", 64_000)
    assert (narrow["handoff"], narrow["hard"]) == (90_000, 130_000)
    assert watermark_thresholds(cfg, "in_progress")["handoff"] == 90_000


# --- постановка ребёнка и порядок ---------------------------------------------

FULL_SPEC = """## Как сейчас / как будет
Сейчас шапка перегружена. Будет: четыре элемента. Место — после основы.

## Что сделать
Нужно реализовать шапку — четыре элемента. Шапка должна показывать поиск.
Если конвейер на паузе — пилюля янтарная.

## Контракты и данные
GET /api/v1/pipeline-status уже есть (backend/src/api/controllers/settings/pipeline.py:17).

## Эталон интерфейса
<header class="top"><div class="pill">…</div></header> — состояния: работает, пауза.

## Затрагиваемые компоненты
| frontend/src/app/App.tsx:341 | MODIFY |

## Критерии приёмки
AC-1: headerShell.test.tsx — четыре элемента.

## Границы
Доска — задача «Доска».
""" + ("Подробности правил. " * 70)


def test_task_spec_check_full_and_gaps():
    assert check_task_spec(FULL_SPEC, ["ui"]).ok
    thin = check_task_spec("**Контекст.** см. concept.md §6, см. card.js, см. styles.css", ["ui"])
    assert not thin.ok
    msg = thin.message()
    assert "Критерии приёмки" in msg and "Эталон интерфейса" in msg and "отсылок" in msg
    no_ui = check_task_spec(FULL_SPEC.replace("## Эталон интерфейса", "## Прочее"), ["backend"])
    assert no_ui.ok, "эталон интерфейса обязателен только для ui"


async def test_create_tasks_strict_rejects_thin_spec_and_links_order(_test_db):
    agent_id, code = await _ready_story(_test_db)
    cb = await _create_tasks_cb(_test_db, code, agent_id, spec_mode="strict")
    tool, _ = _tool(RunRequest(task_code=code, context_md="c", create_tasks=cb))
    payload = json.loads(
        (
            await tool(
                {
                    "tasks": [
                        {
                            "title": "Основа",
                            "description_md": FULL_SPEC,
                            "tags": ["ui"],
                            "file_scope": ["frontend/src/tokens.css"],
                        },
                        {
                            "title": "Доска",
                            "description_md": FULL_SPEC,
                            "tags": ["ui", "needs_e2e"],
                            "depends_on": ["Основа"],
                            "file_scope": ["frontend/src/board/**"],
                        },
                        {"title": "Скупая", "description_md": "см. concept.md", "tags": ["ui"]},
                        {"title": "Без контура", "description_md": FULL_SPEC, "tags": []},
                        # FNR-22 4.2.4: первой создаётся «Проверки приёмки», где бы ни стояла
                        {
                            "title": "Проверки приёмки",
                            "description_md": FULL_SPEC,
                            "tags": ["acceptance", "ui"],
                        },
                    ]
                }
            )
        )["content"][0]["text"]
    )
    assert [c["title"] for c in payload["created"]] == ["Проверки приёмки", "Основа", "Доска"]
    assert len(payload["failed"]) == 2
    assert any("тега контура" in f for f in payload["failed"])
    async with _maker(_test_db)() as s:
        base = (await s.execute(sa.select(Task).where(Task.title == "Основа"))).scalar_one()
        board = (await s.execute(sa.select(Task).where(Task.title == "Доска"))).scalar_one()
        rel = (
            await s.execute(
                sa.select(TaskRelation).where(
                    TaskRelation.from_task == board.id, TaskRelation.to_task == base.id
                )
            )
        ).scalar_one()
        assert rel.kind == "blocked_by", "порядок детей — связью, автостарт подождёт основу"


# --- охрана живого конвейера и состав работы ----------------------------------


def test_live_guard_blocks_agent_writes_only(monkeypatch):
    from api.middleware import live_guard

    monkeypatch.setattr(live_guard, "agent_addresses", lambda: frozenset({"172.19.0.5"}))
    assert live_guard.is_agent_write("POST", "/api/v1/flows/common_task/publish", "172.19.0.5")
    assert live_guard.is_agent_write("PATCH", "/api/v1/alias-columns/x", "172.19.0.5")
    assert not live_guard.is_agent_write("GET", "/api/v1/tasks", "172.19.0.5")
    assert not live_guard.is_agent_write("POST", "/api/v1/tasks", "172.19.0.1"), "человек"
    assert not live_guard.is_agent_write("POST", "/v1/messages", "172.19.0.5"), "мост SDK"
    monkeypatch.setenv("HARNESS_LIVE_GUARD", "0")
    assert not live_guard.guard_enabled()
    monkeypatch.setenv("HARNESS_LIVE_GUARD", "1")
    assert live_guard.guard_enabled()


def test_live_guard_host_header_closes_bypasses(monkeypatch):
    """Обход 25.12: через host.docker.internal запрос приходит с адреса шлюза,
    как у человека, — решает заголовок Host."""
    from api.middleware import live_guard

    monkeypatch.setattr(live_guard, "agent_addresses", lambda: frozenset({"172.19.0.5"}))
    w = live_guard.is_agent_write
    gw = "172.19.0.1"
    # человек: браузер на :8088 (nginx передаёт host без порта), curl на :8000
    assert not w("POST", "/api/v1/tasks", gw, "localhost")
    assert not w("POST", "/api/v1/tasks", gw, "localhost:8088")
    assert not w("POST", "/api/v1/tasks", gw, "127.0.0.1:8000")
    assert not w("POST", "/api/v1/tasks", gw, "[::1]:8000")
    # агент: имена из контейнера и прокси превью на своём порту
    assert w("POST", "/api/v1/tasks", gw, "host.docker.internal:8000")
    assert w("POST", "/api/v1/tasks", gw, "host.docker.internal")
    assert w("POST", "/api/v1/tasks", "172.19.0.6", "frontend")
    assert w("POST", "/api/v1/flows/x/publish", gw, "localhost:4174")
    assert w("POST", "/api/v1/tasks", gw, "backend:8000")
    assert not w("GET", "/api/v1/tasks", gw, "host.docker.internal:8000"), "чтение свободно"


def test_run_mix_classifies_and_flags_no_edits():
    from domain.model.run_mix import run_mix

    mix = run_mix(
        [
            ("Read", ""),
            ("Grep", ""),
            ("Bash", "cd /w && grep -rn x src"),
            ("Bash", "npx vitest run"),
            ("Bash", "npx playwright test"),
            ("Bash", "git commit -m x"),
            ("mcp__harness__checklist_sync", ""),
            ("Edit", ""),
        ]
    )
    assert mix["total"] == 8 and mix["edits"] == 1
    assert mix["kinds"]["чтение"] == 3
    assert mix["kinds"]["тесты и сборка"] == 1 and mix["kinds"]["стенды и e2e"] == 1
    assert mix["kinds"]["git"] == 1 and mix["kinds"]["протокол"] == 1


async def test_read_guard_denies_whole_large_file(tmp_path):
    from daemon.runner.tool_truncator import read_guard_hook

    big = tmp_path / "Big.tsx"
    big.write_text("".join(f"export function f{i}() {{}}\n" for i in range(600)), encoding="utf-8")
    small = tmp_path / "small.ts"
    small.write_text("const a = 1\n", encoding="utf-8")
    hook = read_guard_hook(None, 400)
    denied = await hook({"tool_name": "Read", "tool_input": {"file_path": str(big)}})
    reason = denied["hookSpecificOutput"]["permissionDecisionReason"]
    assert "600 строк" in reason and "1: export function f0" in reason
    ranged = {"tool_name": "Read", "tool_input": {"file_path": str(big), "offset": 10, "limit": 20}}
    assert await hook(ranged) == {}
    assert await hook({"tool_name": "Read", "tool_input": {"file_path": str(small)}}) == {}


def test_capsule_accepts_code_map():
    from daemon.scheduler.handoff import build_capsule_md

    base = {
        "goal_and_constraints": "цель",
        "done_and_verified": "коммит abc",
        "next_step": "App.tsx:341",
        "pitfalls_and_dead_ends": "нет",
        "workspace_state": "ветка task/AH-9",
    }
    md = build_capsule_md({**base, "code_map": "App.tsx:341-394 — шапка"})
    assert "Карта кода" in md and "App.tsx:341-394" in md
    assert "Карта кода" not in build_capsule_md(base)
