"""Решение по остановке задачи (0040).

Блок, который снимает человек, несёт вопрос с вариантами, последствиями и
рекомендацией. Выбор исполняет система: задача возвращается на этап, где её
остановили, решение уходит агенту комментарием человека. Блоки «ждёт связанную
задачу» решения не требуют — их снимает закрытие связей.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field

import sqlalchemy as sa
from repository.models import Chronicle, Task, TaskComment, TaskQuestion, User
from sqlalchemy.ext.asyncio import AsyncSession

DECISION = "decision"
# снимаются сами: закрытие связей, зеркало истории
SELF_RESOLVING = frozenset({"LINKS", "M4"})
LABEL_MAX = 120
QUESTION_MAX = 4000

SPLIT_NOTE = (
    "Раздели оставшуюся работу на части поменьше: если задача входит в историю — "
    "заведи связанные задачи (tasks_create) и доделай первую часть сама; иначе "
    "перечисли части в отчёте и сделай первую."
)
LINKED_RESEARCH_NOTE = (
    "Вынеси неясное в отдельную связанную задачу-изыскание (tasks_create со связью) "
    "и жди её итога; эта задача продолжит после него."
)


@dataclass(frozen=True)
class Option:
    label: str
    effect: str = ""
    do: str = "resume"  # resume | supersede
    note: str = ""  # поручение агенту вместе с решением
    codes: tuple[str, ...] = ()  # supersede: чью сданную работу заменяет задача
    to: str | None = None  # этап возврата вместо «где остановили»

    def as_json(self) -> dict:
        out: dict = {"label": self.label[:LABEL_MAX], "effect": self.effect, "do": self.do}
        if self.note:
            out["note"] = self.note
        if self.codes:
            out["codes"] = list(self.codes)
        if self.to:
            out["to"] = self.to
        return out

    @classmethod
    def from_json(cls, raw: dict) -> Option:
        return cls(
            label=str(raw.get("label") or ""),
            effect=str(raw.get("effect") or ""),
            do=str(raw.get("do") or "resume"),
            note=str(raw.get("note") or ""),
            codes=tuple(str(c) for c in raw.get("codes") or ()),
            to=raw.get("to") or None,
        )


@dataclass
class Decision:
    question: str
    options: list[Option] = field(default_factory=list)
    recommended: int | None = None


def choice_decision(question: str, choices: list[str], recommended: str | int | None) -> Decision:
    """Варианты агента или человека: каждый — возврат в работу с выбранным вариантом."""
    labels = [str(c).strip()[:LABEL_MAX] for c in choices if str(c).strip()]
    effects = option_effects(question, len(labels))
    options = [
        Option(label=c, effect=e, note=f"Человек выбрал вариант «{c}» — действуй по нему.")
        for c, e in zip(labels, effects, strict=True)
    ]
    return Decision(
        question=question, options=options, recommended=recommended_index(labels, recommended)
    )


def option_effects(question: str, count: int) -> list[str]:
    """Последствия вариантов из раздела «Варианты» обращения: «1. <что> — <к чему
    приведёт>» по порядку; не разобралось — пустые (текст обращения остаётся)."""
    import re

    from domain.model.appeal import OPTIONS, sections

    body = sections(question or "").get(OPTIONS, "")
    items = [i.strip() for i in re.split(r"(?:^|\s)\d+[.)]\s+", body) if i.strip()]
    if len(items) != count:
        return [""] * count
    return [i.split(" — ", 1)[1].strip().rstrip(".") if " — " in i else "" for i in items]


def recommended_index(labels: list[str], recommended: str | int | None) -> int | None:
    if recommended is None or not labels:
        return None
    rec = str(recommended).strip().rstrip(".")
    if rec.isdigit():
        n = int(rec)
        return n - 1 if 1 <= n <= len(labels) else None
    for i, c in enumerate(labels):
        if rec == c or c.startswith(rec):
            return i
    return None


def _question(reason: str) -> str:
    return (
        f"**Что случилось.** {(reason or 'Причина не указана').strip()}\n\n"
        "**Что нужно от вас.** Выберите вариант — система выполнит его сама. "
        "Комментарий к выбору агент получит вместе с решением."
    )


_BACK = "Вернуть в работу с уточнением"
_BACK_EFFECT = "Агент продолжит этап — напишите в комментарии, что уточнить или на что опереться"
_SPLIT = Option(
    "Разбить задачу на части",
    "Агент разделит оставшуюся работу и доделает первую часть",
    note=SPLIT_NOTE,
)
_LINKED = Option(
    "Вынести изыскание в отдельную задачу",
    "Агент заведёт связанную задачу на изыскание и будет ждать её итог",
    note=LINKED_RESEARCH_NOTE,
)


def system_decision(key: str, reason: str, *, story_child: bool = False) -> Decision:
    """Варианты для блоков, которые ставит сама система; первый — рекомендуемый."""
    back = Option(_BACK, _BACK_EFFECT, note="Начни с комментария человека к решению.")
    catalog: dict[str, list[Option]] = {
        "NO_PROGRESS": [
            Option(
                _BACK,
                _BACK_EFFECT,
                note="Задачу вернули после остановки «нет прогресса»: начни с комментария "
                "человека, двигай чеклист и фиксируй результат в отчёте.",
            ),
            *([_LINKED] if story_child else []),
        ],
        "RESEARCH": [
            Option(
                "Подвести итог и перейти к правкам",
                "Агент сведёт заметки в план и начнёт правки по нему",
                note="Изыскание закончено решением человека: подведи итог в досье и "
                "переходи к правкам по нему.",
            ),
            Option(
                "Продолжить изыскание",
                "Агент получит ещё несколько прогонов на изыскание — счёт начнётся заново",
                note="Человек разрешил продолжить изыскание: доведи его и подведи итог в досье.",
            ),
            *([_LINKED] if story_child else []),
        ],
        "CHECK_FAIL": [
            Option(
                "Ошибка в работе — исправить",
                "Задача вернётся разработчику: он исправит работу так, чтобы проверки прошли; "
                "счёт красных проверок обнулится",
                note="Проверки признаны верными: исправь причины их провала (блок «Проверки»).",
                to="in_progress",
            ),
            Option(
                "Неверна сама проверка",
                "Агент не будет подгонять работу под проверку и оформит её исправление",
                note="Человек считает проверку неверной: не подгоняй работу под неё. Если "
                "задача входит в историю — заведи связанную задачу на исправление проверки "
                "(что именно не так) и жди её итога; иначе опиши в отчёте, что не так.",
            ),
        ],
        "LOOP_WATCHDOG": [
            Option(
                "Уточнить постановку и вернуть в работу",
                "Агент продолжит с вашим уточнением — напишите его в комментарии",
                note="Исполнитель и проверяющий понимают задачу по-разному: опирайся на "
                "уточнение человека, а не на прежнее прочтение.",
            ),
            Option(
                "Прав проверяющий",
                "Агент выполнит замечания последнего отчёта проверки дословно",
                note="Человек на стороне проверяющего: выполни замечания последнего отчёта "
                "ревью или тестирования дословно.",
            ),
            Option(
                "Прав исполнитель",
                "Агент сдаст работу снова как есть, с вашим комментарием для проверяющего",
                note="Человек на стороне исполнителя: замечания проверки не применяй, сдай "
                "работу снова и приложи комментарий человека для проверяющего.",
            ),
        ],
        "RUN_LIMIT": [
            Option(_BACK, "Счётчик прогонов обнулится; агент продолжит с вашим комментарием"),
            _SPLIT,
        ],
        "EXHAUSTED": [
            Option(_BACK, "Попытки обнулятся; агент продолжит с вашим комментарием"),
            _SPLIT,
        ],
        "MIGRATION_LIMIT": [
            _SPLIT,
            Option(
                "Вернуть в работу как есть", "Счётчик переносов обнулится; этап продолжится целиком"
            ),
        ],
        "IDLE_LIMIT": [
            Option(
                "Модель в порядке — вернуть в работу", "Счёт обрывов обнулится; агент продолжит"
            ),
            _SPLIT,
        ],
        "BUDGET": [
            Option(
                "Лимит поднят — вернуть в работу",
                "Сначала поднимите «Бюджет токенов на задачу» в настройках демона — иначе "
                "задача остановится снова",
            )
        ],
        "INFRA": [
            Option("Среда исправлена — вернуть в работу", "Прогон запустится заново"),
        ],
        "AUTO_BLOCK": [
            Option("Агент назначен — вернуть в работу", "Задачу возьмёт назначенный агент этапа"),
        ],
        "DENY": [
            Option(
                "Вернуть в работу",
                "Агент продолжит этап и сначала выполнит условия перехода",
                note="Переход, который ты пытался сделать, процесс не разрешает: сначала "
                "выполни условия этапа (причина отказа — в хронике).",
            )
        ],
        "AGENT_REPORT": [
            Option("Вернуть в работу с моим ответом", "Агент продолжит этап с учётом комментария"),
        ],
    }
    options = catalog.get(key) or [back]
    return Decision(question=_question(reason), options=options, recommended=0)


def merge_guard_decision(reason: str, codes: list[str]) -> Decision:
    """Повторная остановка защиты ветки: решает человек, заменяет ли задача работу соседей."""
    listed = ", ".join(codes)
    question = (
        _question(reason)
        + "\n\n**Как выбрать.** Если удалённое — старая версия того, что задача по постановке "
        "делает заново (например, экран переделан по прототипу), выберите первый вариант. "
        "Если удаление случайное — второй."
    )
    return Decision(
        question=question,
        options=[
            Option(
                "Задача заменяет эту работу",
                f"В постановку добавится строка «Заменяет работу: {listed}», задача вернётся на "
                "этап, где её остановили, и вольётся",
                do="supersede",
                codes=tuple(codes),
            ),
            Option(
                "Вернуть удалённое",
                "Разработчик восстановит сданную работу соседних задач в своей ветке",
                to="in_progress",
                note="Человек решил: удаление чужой сданной работы не задумано — верни "
                "удалённое и сдай работу снова.",
            ),
        ],
        recommended=None,
    )


# ---------- жизненный цикл решения ----------


async def cancel_open_decisions(session: AsyncSession, task_id) -> None:
    await session.execute(
        sa.update(TaskQuestion)
        .where(
            TaskQuestion.task_id == task_id,
            TaskQuestion.kind == DECISION,
            TaskQuestion.status == "open",
        )
        .values(status="cancelled")
    )


async def open_decision(
    session: AsyncSession, task: Task, decision: Decision, *, author_id=None
) -> TaskQuestion | None:
    await cancel_open_decisions(session, task.id)
    options = [o for o in decision.options if o.label.strip()]
    if not options:
        return None
    rec = decision.recommended
    row = TaskQuestion(
        task_id=task.id,
        agent_id=author_id,
        kind=DECISION,
        question=decision.question[:QUESTION_MAX],
        choices=[o.label[:LABEL_MAX] for o in options],
        options=[o.as_json() for o in options],
        recommended=rec if rec is not None and 0 <= rec < len(options) else None,
        status="open",
        expires_at=None,
    )
    session.add(row)
    from usecase.journal.notifications import raise_event

    await raise_event(
        session,
        task.code,
        "blocked",
        f"{task.code}: нужно ваше решение — {(task.blocked_reason or '').strip()[:160]}",
        tech_detail=task.blocked_reason,
    )
    return row


async def open_block_decision(
    session: AsyncSession,
    task: Task,
    rule: str | None,
    reason: str,
    *,
    decision: Decision | None = None,
    options_key: str | None = None,
    author_id=None,
) -> None:
    """Решение к блоку: свои варианты (агент, человек) или каталог системы."""
    if rule in SELF_RESOLVING:
        await cancel_open_decisions(session, task.id)
        return
    if decision is None or not decision.options:
        decision = system_decision(
            options_key or rule or "", reason, story_child=task.story_id is not None
        )
    await open_decision(session, task, decision, author_id=author_id)


def mark_blocked_from(task: Task, prev: str | None) -> None:
    if prev and prev != "blocked":
        task.blocked_from = prev


# ---------- исполнение решения ----------


async def resume_target(
    session: AsyncSession, task: Task, preferred: str | None = None
) -> str | None:
    """Этап возврата: заданный вариантом (если он есть в схеме типа задачи), иначе где
    задачу остановили; без следа — ближайший рабочий из рёбер блока."""
    from domain.transition.engine import STAGE_ORDER
    from domain.transition.graph import load_graph

    from usecase.task.transition import task_flow_version_id

    graph = await load_graph(session, await task_flow_version_id(session, task))
    if preferred and preferred in graph.statuses:
        return preferred
    if task.blocked_from and task.blocked_from in graph.statuses:
        return task.blocked_from
    targets = [e.to_status for e in graph.edges_from("blocked") if e.to_status != "canceled"]
    targets.sort(key=lambda s: STAGE_ORDER.get(s, 99))
    return targets[0] if targets else None


async def return_to_work(
    session: AsyncSession, actor: User, code: str, *, comment: str, to: str | None = None
) -> dict:
    """Человек вернул задачу из блока: легальное ребро, а без него — форс (решение
    человека). Отказ гейта (например, связь не закрыта) оставляет задачу в блоке."""
    from domain.model.validators import DomainError

    from usecase.task.transition import TransitionDenied, apply_force, apply_transition

    task = (await session.execute(sa.select(Task).where(Task.code == code))).scalar_one()
    if task.status_key != "blocked":
        return {"applied": False, "reason": "Задача уже не заблокирована"}
    target = await resume_target(session, task, preferred=to)
    if not target:
        return {"applied": False, "reason": "Не найден этап для возврата — переведите вручную"}
    try:
        await apply_transition(session, actor, code, target, comment=comment, commit=False)
    except TransitionDenied as denied:
        return {"applied": False, "reason": denied.reason}
    except DomainError:
        await apply_force(session, actor, code, target, comment)
    return {"applied": True, "status": target}


def add_supersedes(session: AsyncSession, task: Task, codes: tuple[str, ...]) -> None:
    """Строка «Заменяет работу» по решению человека — служебная: версия эталона и
    заверенный план не устаревают."""
    from infrastructure.git.merge_guard import superseded_siblings

    from usecase.story.reference import desc_hash

    missing = [c for c in codes if c.upper() not in superseded_siblings(task.description_md)]
    if not missing:
        return
    line = "**Заменяет работу:** " + ", ".join(sorted({*missing}))
    task.description_md = f"{line}\n\n{task.description_md or ''}"
    task.ref_hash = desc_hash(task.description_md)
    session.add(
        Chronicle(
            task_id=task.id,
            event_type="field",
            author_kind="auto",
            rule_code="DECISION",
            message=f"Решение человека: в постановку добавлена строка «{line.replace('**', '')}» "
            "(служебная — эталон не меняется)",
        )
    )


async def answer_decision(
    session: AsyncSession,
    actor: User,
    task: Task,
    q: TaskQuestion,
    *,
    choice: int | None,
    text: str,
) -> dict:
    options = [Option.from_json(o) for o in (q.options or [])] or [
        Option(label=c) for c in (q.choices or [])
    ]
    text = (text or "").strip()
    if choice is None and text:
        choice = next((i for i, o in enumerate(options) if o.label == text), None)
    opt = options[choice] if choice is not None and 0 <= choice < len(options) else None
    extra = text if opt is None or text != opt.label else ""
    q.answer = (opt.label + (f" — {extra}" if extra else "")) if opt else text
    q.status = "answered"
    q.answered_by = actor.id
    q.answered_at = dt.datetime.now(dt.timezone.utc)

    body = f"Решение по остановке: «{opt.label}»." if opt else "Ответ на остановку."
    if opt and opt.note:
        body += f" {opt.note}"
    if extra:
        body += f"\nКомментарий: {extra}"
    session.add(TaskComment(task_id=task.id, author_id=actor.id, body=body[:4000]))
    if opt and opt.do == "supersede" and opt.codes:
        add_supersedes(session, task, opt.codes)
    label = opt.label if opt else text[:200]
    return await return_to_work(
        session, actor, task.code, comment=f"Решение: {label}", to=opt.to if opt else None
    )
