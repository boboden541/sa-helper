"""Хелперы планировщика: паузы ретраев, сортировка очереди, хроники.

Вынесено из scheduler.py (рефакторинг 04.11.2026, решение владельца —
лимит 800 строк на файл); поведение не менялось.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import logging

import sqlalchemy as sa
from domain.transition.engine import UNKNOWNS_OPEN
from repository.models import TaskRun
from sqlalchemy.ext.asyncio import AsyncSession

from daemon.config import retry_pauses_minutes


async def acceptance_work_timeout(session: AsyncSession, task, cfg: dict[str, str]) -> int:
    """Work-лимит прогона в секундах: общий daemon.timeout_work_seconds, а для
    статусов с поведением acceptance_budget — жёсткий бюджет приёмки
    (daemon.acceptance_budget_minutes, по умолчанию 60 мин). Поведение
    потреблено демоном — раньше флаг висел в данных без единого читателя
    (анализ 09.11.2026): сквозной прогон ПСИ длиннее обычной разработки,
    дефолтный work-лимит (30 мин) рвал приёмку на середине."""
    from domain.flow.behaviors import ACCEPTANCE_BUDGET, has_behavior

    if await has_behavior(session, task, ACCEPTANCE_BUDGET):
        return int(cfg.get("daemon.acceptance_budget_minutes") or 60) * 60
    return int(cfg["daemon.timeout_work_seconds"])


def norm_task_title(title: str) -> str:
    """Нормализация title для идемпотентности создания детей истории (AH-195,
    AH-196): strip + схлопывание пробелов — «Подзадача  А» и « Подзадача А »
    считаются одной задачей."""
    return " ".join((title or "").split())


CHILD_TITLE_MAX = 64


def fit_child_title(title: str, description_md: str = "") -> tuple[str, str]:
    """Лимит названия задачи 64 символа (validators): длинный title агента
    обрезается с «…», полный текст переезжает в начало описания. Инцидент
    AH-278: подзадача ревизии ПСИ молча не создалась (название 76 символов) —
    замечание ревизора терялось."""
    if len(title) <= CHILD_TITLE_MAX:
        return title, description_md
    fitted = title[: CHILD_TITLE_MAX - 1].rstrip() + "…"
    note = f"Полное название: {title}"
    return fitted, f"{note}\n\n{description_md}" if description_md else note


CHILD_TAGS_LIMIT = 8
# лимит домена (validate_tags max_total): метки Планировщика + авторский by_ai
CHILD_TAGS_TOTAL_LIMIT = CHILD_TAGS_LIMIT + 1


def normalize_child_tags(raw) -> list[str]:
    """tags[] подзадачи декомпозиции (AH-378), общий для обеих дорог создания
    детей — блок tasks_create отчёта (AH-195) и MCP create_tasks (AH-196).

    Список строк: не-строки — мусор (фильтр), голая строка разворачивается
    в один тег (молчаливая потеря needs_e2e хуже снисходительности), «#» и
    пробелы срезаются, дубли схлопываются с сохранением порядка. Больше
    CHILD_TAGS_LIMIT уникальных — DomainError: применяющая сторона кладёт
    элемент в хронику/failed с причиной, остальные дети не страдают."""
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    for t in raw:
        if not isinstance(t, str):
            continue
        label = t.strip().lstrip("#").strip()
        if label and label not in out:
            out.append(label)
    if len(out) > CHILD_TAGS_LIMIT:
        from domain.model.validators import DomainError

        raise DomainError(
            f"Максимум {CHILD_TAGS_LIMIT} тегов на подзадаче (передано {len(out)})",
            tech=f"tags={out!r}",
            field="tags",
        )
    return out


async def active_child_titles(session: AsyncSession, story_id) -> set[str]:
    """Нормализованные title действующих (не терминальных) детей истории —
    общий хелпер сверки идемпотентности по title для обеих дорог создания
    подзадач: блок tasks_create отчёта (AH-195) и MCP-инструмент create_tasks
    по ходу работы (AH-196).

    IS NOT TRUE при isouter-джойне честно считает активным ребёнка без строки
    статуса — молчаливый дубль хуже лишней проверки."""
    from repository.models import FlowStatus

    return {
        norm_task_title(t)
        for t in (
            await session.execute(
                sa.select(Task.title)
                .join(
                    FlowStatus,
                    sa.and_(
                        FlowStatus.flow_version_id == Task.flow_version_id,
                        FlowStatus.status_key == Task.status_key,
                    ),
                    isouter=True,
                )
                .where(Task.story_id == story_id, FlowStatus.is_terminal.is_not(True))
            )
        ).scalars()
    }


async def active_run_id(session, task_id) -> str | None:
    """Id активного прогона задачи (для лога прогона); None — активного нет."""
    return (
        await session.execute(
            sa.select(TaskRun.id)
            .where(TaskRun.task_id == task_id, TaskRun.finished_at.is_(None))
            .order_by(TaskRun.started_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()


from repository.models import Task

log = logging.getLogger("daemon")


# коды причин, при которых следующий прогон получает ДОКУМЕНТ вместо блока
# действий (СТ FNR_17 §4.3.4): handoff — документ агента, paused — запасной
# документ демона, context_migration — капсула FR-6.3 (агент или демон);
# прочие обрывы (turns_limit/timeout_*/soft_turns/no_report) —
# прежний блок последних действий. Определён здесь (helpers), а не в handoff.py:
# handoff.py уже импортирует хелперы отсюда — обратный импорт дал бы цикл.
HANDOFF_CONTEXT_CODES = frozenset({"handoff", "paused", "context_migration"})


async def _next_retry_at(
    session: AsyncSession, task_id, status_key: str, cfg: dict[str, str]
) -> dt.datetime | None:
    """Пауза перед повторным запуском (ФТ-ah-33): растущая серия 1 → 5 → 15 мин.

    Особые исходы (без выжигания попыток):
    - перехват человеком (interrupted) — максимальная пауза: у человека тихое окно,
      чтобы забрать задачу себе, а демон не перезапускал агента у него из рук;
    - успех без перехода (тот же статус) — промежуточный отчёт: прогон продвинул
      работу (код или состояние — критерий дозора застоя, stall_count = 0) —
      первая ступень, как у плановой смены сессии; ничего не изменил — максимальная
      пауза (повтор сразу же — вечный цикл; второй такой прогон блокирует дозор);
    - прогон, закрытый передачей работы (handoff/paused/context_migration —
      СТ §4.4.1, AH-290, FNR-21 FR-6.2), паузы не создаёт вовсе: свежая
      сессия стартует на первом тике."""
    from repository.models import TaskRun

    row = (
        await session.execute(
            sa.select(
                TaskRun.finished_at,
                TaskRun.attempt_no,
                TaskRun.outcome,
                TaskRun.status_key,
                TaskRun.reason_code,
            )
            .where(
                TaskRun.task_id == task_id,
                TaskRun.outcome.in_(("failed", "interrupted", "success")),
            )
            .order_by(TaskRun.finished_at.desc())
            .limit(1)
        )
    ).first()
    if row is None:
        return None
    stall = (
        await session.execute(sa.select(Task.stall_count).where(Task.id == task_id))
    ).scalar_one_or_none()
    return _retry_at_from_run(row, status_key, cfg, progressed=not stall)


def _retry_at_from_run(
    run, status_key: str, cfg: dict[str, str], progressed: bool = False
) -> dt.datetime | None:
    """Чистая часть расчёта паузы: run = (finished_at, attempt_no, outcome,
    status_key[, reason_code]) — общий для одиночного и пакетного чтения
    (анализ 30.10.2026). Пятый элемент (reason_code) опционален: старые
    4-элементные кортежи читаются как прежде.

    None — паузы нет (СТ §4.4.1.5, AH-290): последний прогон закрыт передачей
    работы (interrupted + handoff/paused). Прочие interrupted (ручной перехват
    без кода, stale_status) — прежняя максимальная пауза (ФТ-ah-32,
    AC-4.4.1.7/8). Исключение — soft_turns: плановая смена сессии, не сбой;
    с FNR-21 (soft_turns=60) ротации штатны, и 15 минут на критическом пути
    истории дороже спасаемого контекста — первый шаг лестницы как debounce
    (AH-381/383, 23.12.2026)."""
    pauses = retry_pauses_minutes(cfg)
    finished_at, attempt_no, outcome, run_sk = run[0], run[1], run[2], run[3]
    reason = run[4] if len(run) > 4 else None
    if outcome == "interrupted" and reason in HANDOFF_CONTEXT_CODES:
        return None
    if outcome == "interrupted" and reason == "soft_turns":
        return finished_at + dt.timedelta(minutes=pauses[0])
    if outcome == "success" and run_sk == status_key and progressed:
        # промежуточный отчёт с продвижением — 15 минут на каждой смене сессии
        # стоили историям часов простоя (29.12: 42 паузы, 13 ч за неделю)
        return finished_at + dt.timedelta(minutes=pauses[0])
    # «success на той же стадии»: сравнение ключей остаётся (хелпер синхронный,
    # kind-запрос требует async) — перенесено в baseline grep-барьера (ФНР-16)
    if outcome in ("interrupted", "success") and (outcome == "interrupted" or run_sk == status_key):
        return finished_at + dt.timedelta(minutes=pauses[-1])
    attempt = min(attempt_no, len(pauses)) - 1
    return finished_at + dt.timedelta(minutes=pauses[max(attempt, 0)])


async def task_id_by_code(session, code):

    return (await session.execute(sa.select(Task.id).where(Task.code == code))).scalar_one()


async def git_diff_stat_summary(cwd: str | None, base_branch: str | None) -> str:
    """Сводка диффа ветки задачи для лёгкого старта (FNR-21 FR-6.3):
    committed (base...HEAD) + незафиксированное, суммарно до 3000 символов.
    Сбой git не ошибка — пустая строка, секция просто не добавляется."""
    if not cwd:
        return ""
    cmds = [["git", "diff", "--stat", "--abbrev=10"]]
    if base_branch:
        cmds.insert(0, ["git", "diff", "--stat", "--abbrev=10", f"{base_branch}...HEAD"])
    chunks: list[str] = []
    for cmd in cmds:
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                cwd=str(cwd),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            out, _err = await asyncio.wait_for(proc.communicate(), timeout=15)
        except (OSError, asyncio.TimeoutError):
            continue
        if proc.returncode == 0:
            text = out.decode(errors="replace").strip()
            if text:
                chunks.append(text)
    return "\n".join(chunks)[:3000]


async def left_by_auto(session: AsyncSession, task_id, since) -> bool:
    """Задачу уведено со статуса АВТОМАТОМ после момента `since`: есть хотя бы
    один переход и все переходы сделаны субъектом auto (человек или сосед-агент
    → False). Решает судьбу отчёта прогона, чей статус истёк: авто-увод —
    действие самого агента сработало автоправило, отчёт применяется."""
    from repository.models import Chronicle

    kinds = (
        (
            await session.execute(
                sa.select(Chronicle.author_kind).where(
                    Chronicle.task_id == task_id,
                    Chronicle.event_type.in_(("transition", "force")),
                    Chronicle.created_at > since,
                )
            )
        )
        .scalars()
        .all()
    )
    return bool(kinds) and all(k == "auto" for k in kinds)


def blocked_reason_from_summary(summary: str, limit: int = 500) -> str:
    """Причина блокировки для карточки: агент начинает summary с отчёта о работе,
    а причину блокировки пишет в КОНЦЕ (VITRINA-37: «Итог: …» обрезалось ровно
    перед сутью). Берём хвост целиком: обрыв в начале причины информативнее
    её отсутствия."""
    reason = (summary or "").strip()
    if len(reason) <= limit:
        return reason
    return "…" + reason[-(limit - 1) :]


def targeted_retry_block(
    denied_reason: str | None, open_items: list[dict], denial_code: str | None = None
) -> str | None:
    """Блок «прицельный перепрогон» для контекста: прошлый прогон упёрся в
    гейт — следующий агент устраняет ТОЛЬКО причину отказа, не повторяет
    подтверждённое (экономия: десятки минут и мегакэш на повтор этапа).
    Чеклист-коды получают перечень открытых пунктов; остальные — указание
    работать по причине отказа."""
    if not denied_reason:
        return None
    head = (
        "## Прицельный перепрогон (важно)\n"
        f"Прошлый прогон выполнил работу, но переход отклонён гейтом: {denied_reason}.\n"
    )
    if denial_code == UNKNOWNS_OPEN:
        return (
            head + "Закрой перечисленные неизвестности по id (unknowns отчёта со "
            "status=resolved и resolution — чем закрыта каждая) или объясни в "
            "claims, почему препятствие устранено; подтверждённое не повторяй."
        )
    if denial_code == MERGE_CONFLICT:
        return (
            "## Прицельный перепрогон (важно)\n"
            f"Прошлый прогон выполнил работу, но слияние ветки задачи в основную "
            f"не удалось — конфликт git: {denied_reason}\n"
            "Разреши конфликт сам (это часть этапа, работа этапа уже подтверждена "
            "— тесты и отчёт не повторяй):\n"
            "1. В рабочей копии выполни `git merge main` (или базовая ветка проекта).\n"
            "2. Устрани маркеры `<<<<<<<` в конфликтных файлах: ЧУЖИЕ секции "
            "(из main) не выбрасывай — объединяй обе стороны; для append-only "
            "журналов (CHANGELOG) оставь обе записи.\n"
            "3. `git add <файлы>` и `git commit` с осмысленным сообщением.\n"
            "4. Предложи переход снова — слияние в основную ветку теперь пройдёт."
        )
    if not open_items:
        if not denial_code:
            return None
        return (
            head + "Работа этапа уже сделана (отчёт и артефакт — выше в контексте): "
            "устрани ТОЛЬКО причину отказа и предложи переход снова. Полный "
            "регресс, перечитывание кода и повтор прогонов не нужны — "
            "подтверждённое прошлым прогоном не переделывай."
        )
    lines = [f"{it['kind']}#{it['position']}: {it['text']} ({it['status']})" for it in open_items]
    return (
        head
        + "Единственное препятствие — открытые пункты чеклиста:\n"
        + "\n".join(f"- {line}" for line in lines)
        + "\nВерифицируй ТОЛЬКО эти пункты (полный регресс не повторяй — он уже "
        "пройден прошлым прогоном), закрой их в checklist_updates и предложи переход."
    )


# отказ слияния перед done — не гейт flow, а код прицельного перепрогонного
# контекста: следующий прогон разрешает конфликт агентом (MERGE_FAILED-блок
# больше не блокирует задачу сразу — цикл ограничен лестницей попыток)
MERGE_CONFLICT = "merge_conflict"

# коды отказов гейтов, при которых повторный прогон получает прицельный блок
# (строки «checklist…» — три чеклист-кода; остальные — домен/оракулы)
GATE_RETRY_CODES = frozenset(
    {
        "checklist_not_closed",
        "checklist_failed",
        "checklist_not_created",
        "links_blocked",
        "psi_failed",
        "plan_stale",
        "artifact_missing",
        "check_failed",
        "evidence_mismatch",
        "unknowns_open",
        "runner_agent",
        MERGE_CONFLICT,
    }
)


async def handoff_lines(session: AsyncSession, run_id: str, limit: int = 20) -> list[str]:
    """Строки handoff-блока: последние действия прогона С КОМАНДАМИ — для Bash
    берётся команда из data.input.command, для Edit/Write — file_path (раньше
    в handoff уходили голые имена инструментов, и продолжать было не с чего)."""
    rows = (
        (
            await session.execute(
                sa.text(
                    "SELECT kind, left(coalesce(text,''),300) AS txt, data "
                    "FROM task_run_log "
                    "WHERE run_id = :r AND kind IN ('tool', 'thinking') "
                    "AND coalesce(text, '') <> '' "
                    "ORDER BY seq DESC LIMIT :n"
                ),
                {"r": str(run_id), "n": limit},
            )
        )
        .mappings()
        .all()
    )
    lines: list[str] = []
    for row in reversed(rows):
        kind, txt = row["kind"], (row["txt"] or "").strip()
        detail = ""
        if kind == "tool":
            data = row.get("data") or {}
            inp = data.get("input") or {}
            if isinstance(inp, dict):
                command = inp.get("command")
                path = inp.get("file_path") or inp.get("path")
                if command:
                    detail = f": {str(command)[:280]}"
                elif path:
                    detail = f": {str(path)[:280]}"
        lines.append(f"- [{kind}] {txt}{detail}"[:400])
    return lines


def _chronicle(task_id, rule: str, message: str):
    from repository.models import Chronicle

    return Chronicle(
        task_id=task_id, event_type="agent", author_kind="auto", rule_code=rule, message=message
    )


# исходы, при которых агент НЕ успел/не смог отписаться сам — след сессии
# пишет демон (решение владельца 04.11.2026 «комментарий обязателен даже при
# мягком переключении сессии»)
HANDOFF_OUTCOMES = frozenset(
    {
        "soft_turns",
        "timeout_start",
        "timeout_work",
        "timeout_idle",
        "turns_limit",
        "no_report",
        "context_migration",
    }
)

# обрывы среды и плановые смены сессии не считаются стагнацией «без изменений»:
# агент не успел показать прогресс — два таких обрыва подряд раньше
# блокировали тестировщика NO_PROGRESS (AH-287/AH-296, 11.12.2026)
STALL_EXEMPT_OUTCOMES = frozenset(
    {
        "soft_turns",
        "timeout_start",
        "timeout_work",
        "timeout_idle",
        "turns_limit",
        "no_report",
        "stale_status",
        "context_migration",
    }
)

# Решение владельца 25.12 (ночь AH-384): попытка сгорает только на неудаче
# работы агента. Сбои среды — тишина модели, гонка подготовки прогона,
# перенос контекста — попытку не тратят: задача ждёт повтора, не блокируется
ATTEMPT_FREE_OUTCOMES = frozenset({"timeout_start", "timeout_idle", "context_migration"})

_HANDOFF_HEADLINES = {
    "soft_turns": "Сессия оборвана мягким лимитом ходов — отчёт не был возвращён",
    "timeout_start": "Таймаут старта прогона — процесс остановлен демоном",
    "timeout_work": "Таймаут работы прогона — процесс остановлен демоном",
    "timeout_idle": "Модель долго молчала — процесс остановлен демоном, попытка не списана",
    "turns_limit": "Исчерпан жёсткий лимит ходов — отчёт не был возвращён",
    "no_report": "Агент не вернул отчёт по контракту",
    "context_migration": (
        "Миграция контекста: окно модели достигло порога — работа передана капсулой"
    ),
}


async def write_handoff_comment(maker, task_id, agent_id, run_id, headline: str) -> bool:
    """[handoff]-комментарий в карточку от имени агента: сессия кончилась без
    отчёта — следующий агент и человек видят по карточке, на чём остановились.
    Источник — хвост лога прогона, тот же форматтер, что у handoff-блока
    контекста (с командами). Пустой лог (агент не начал работать) —
    комментария нет: нечего докладывать. True — комментарий записан."""
    from repository.models import TaskComment

    async with maker() as s:
        lines = await handoff_lines(s, str(run_id), limit=8)
        if not lines:
            return False
        body = [f"[handoff] {headline}. Последние действия сессии:"]
        body += lines
        body.append("Следующий прогон продолжит с этого места.")
        s.add(TaskComment(task_id=task_id, author_id=agent_id, body="\n".join(body)[:4000]))
        await s.commit()
        return True


def stage_passport_chronicle(task_id, run_row):
    """Хроника «Паспорт этапа» (решение владельца 22.12, AH-374): фактическая
    стоимость работы — в карточку сразу при применении отчёта; перерасход
    виден на месте. Токенов нет — запись не создаётся (None)."""
    import datetime as dt

    from daemon.scheduler.helpers import _chronicle

    tok_in = int(getattr(run_row, "input_tokens", 0) or 0)
    tok_out = int(getattr(run_row, "output_tokens", 0) or 0)
    tok_cache = int(getattr(run_row, "cache_tokens", 0) or 0)
    if not (tok_in or tok_out or tok_cache):
        return None
    mins = ""
    if run_row.started_at is not None:
        ended = run_row.finished_at or dt.datetime.now(dt.timezone.utc)
        mins = f", ~{max(1, int((ended - run_row.started_at).total_seconds() // 60))} мин"
    msg = (
        f"Паспорт этапа: токенов {tok_in + tok_out + tok_cache} "
        f"(вход {tok_in} / кэш {tok_cache} / выход {tok_out}){mins}"
    )
    return _chronicle(task_id, "agent", msg)


async def run_mix_suffix(session, run_id) -> str:
    """Хвост паспорта этапа (B-5.6, 25.12.2026): состав работы прогона и
    сигнал «сессия без правок» — куда ушли токены, видно на карточке."""
    if not run_id:
        return ""
    from domain.model.run_mix import run_mix

    try:
        rows = (
            await session.execute(
                sa.text(
                    "SELECT text, coalesce(data->'input'->>'command', '') FROM task_run_log "
                    "WHERE run_id = :r AND kind = 'tool'"
                ),
                {"r": str(run_id)},
            )
        ).all()
    except sa.exc.SQLAlchemyError:
        return ""
    mix = run_mix([(str(t or ""), str(c or "")) for t, c in rows])
    if not mix["total"]:
        return ""
    top = sorted(mix["share"].items(), key=lambda kv: -kv[1])[:3]
    parts = ", ".join(f"{k} {round(v * 100)}%" for k, v in top if v)
    flag = "; ⚠ сессия без правок файлов" if mix["edits"] == 0 and mix["total"] >= 15 else ""
    return f"; работа: {parts}{flag}"


async def is_context_stop(session, run_id) -> bool:
    """Запрос остановки поставил стоп-кран окна контекста, а не человек:
    в логе прогона есть маркер watermark-монитора «миграция контекста» или
    событие остановки с причиной context_window (25.12.2026)."""
    if not run_id:
        return False
    found = (
        await session.execute(
            sa.text(
                "SELECT 1 FROM task_run_log WHERE run_id = :r AND ("
                "(kind = 'system' AND text LIKE 'миграция контекста%') OR "
                "(kind = 'stop' AND data->>'cause' = 'context_window')) LIMIT 1"
            ),
            {"r": str(run_id)},
        )
    ).first()
    return found is not None
