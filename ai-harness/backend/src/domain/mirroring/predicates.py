"""ФНР-16: библиотека предикатов автозеркала.

Предикат — именованное условие `(session, task, ctx) -> bool`; реализуется один раз
в коде (они трогают домен), КОМПОЗИЦИЯ — данные: `flow_transition.when`.
Новый вид условия — небольшой ПР; новые комбинации существующих — конфигурация.

`uses` — имена полей MirrorCtx, которые предикат читает: по ним движок строит
отпечаток фактов ребра (защита от циклов автопереходов, engine.decide_mirror).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from repository.models import Task
    from sqlalchemy.ext.asyncio import AsyncSession

    from domain.mirroring.ctx import MirrorCtx

# канонические множества статусов детей (перенос из rules.py; ФНР-16,
# анализ 09.11.2026: ЕДИНСТВЕННОЕ место домена со статусными литералами —
# мост данные→код; ACTIVE_STATUSES graph.py и _OPEN context_bundle — псевдонимы)
CHILD_ACTIVE = frozenset({"in_progress", "in_review", "in_testing"})
CHILD_CLOSED = frozenset({"done", "canceled"})
CHILD_BLOCKED = frozenset({"blocked"})
# blocked_rule ручной блокировки человеком: автоправила из blocked её не снимают
# (FNR-22 4.2.3 п.4 — блокировка AH-384 снята M1 через 44 мс, 26.12.2026)
MANUAL_BLOCK = "MANUAL"


@dataclass(frozen=True)
class Predicate:
    name: str
    description: str  # человекочитаемое — для FlowTab (ФТ-FNR16-04)
    fn: "Callable[[AsyncSession, Task, MirrorCtx], Awaitable[bool]]"
    uses: tuple[str, ...] = ()  # поля MirrorCtx, читаемые предикатом


REGISTRY: dict[str, Predicate] = {}


def predicate(name: str, description: str, uses: tuple[str, ...] = ()):
    def deco(fn):
        REGISTRY[name] = Predicate(name=name, description=description, fn=fn, uses=uses)
        return fn

    return deco


def get(name: str) -> Predicate:
    p = REGISTRY.get(name)
    if p is None:
        raise KeyError(f"Предикат «{name}» не зарегистрирован (библиотека mirroring.predicates)")
    return p


async def satisfied(session: "AsyncSession", task: "Task", ctx, names) -> bool:
    """Конъюнкция предикатов по именам (ребро.when)."""
    for name in names or ():
        if not await get(name).fn(session, task, ctx):
            return False
    return True


# --- условия M1–M5 (перенос литеральных веток rules.py) -----------------------


@predicate("children_any_active", "хотя бы один дочерний элемент в работе", uses=("children",))
async def children_any_active(session, task, ctx) -> bool:
    return any(s in CHILD_ACTIVE for s in ctx.children)


@predicate(
    "children_all_closed", "все дочерние задачи и баги в конечном статусе", uses=("children",)
)
async def children_all_closed(session, task, ctx) -> bool:
    return bool(ctx.children) and all(s in CHILD_CLOSED for s in ctx.children)


@predicate("children_all_blocked", "все дочерние задачи заблокированы", uses=("children",))
async def children_all_blocked(session, task, ctx) -> bool:
    return bool(ctx.children) and all(s in CHILD_BLOCKED for s in ctx.children)


@predicate(
    "blocked_by_children", "история заблокирована детьми (M5), а не собой", uses=("blocked_rule",)
)
async def blocked_by_children(session, task, ctx) -> bool:
    # инцидент VITRINA-1: из blocked поднимается только «детский» блокер
    return ctx.blocked_rule == "M5"


@predicate(
    "blocked_by_conveyor",
    "история заблокирована конвейером, а не человеком",
    uses=("blocked_rule",),
)
async def blocked_by_conveyor(session, task, ctx) -> bool:
    return ctx.blocked_rule != MANUAL_BLOCK


@predicate(
    "story_acceptance_green",
    "последняя пачка пакета приёмки на ветке истории зелёная (нет пакета — как раньше)",
    uses=("story_pack",),
)
async def story_acceptance_green(session, task, ctx) -> bool:
    # FNR-22 4.2.5 п. 5: неизвестность зелёной не считается; пачка-заглушка
    # «исполняется» — тоже не зелёная; истории без пакета (до FNR-22) — п. 7
    pack = getattr(ctx, "story_pack", "absent") or "absent"
    return pack == "absent" or pack.startswith("green:")


@predicate("story_in_progress", "история находится в работе", uses=("story_status",))
async def story_in_progress(session, task, ctx) -> bool:
    return ctx.story_status == "in_progress"


@predicate(
    "psi_plan_registered_current",
    "план ПСИ зарегистрирован и заверен текущим эталоном",
    uses=(
        "psi_plan_ref",
        "ref_version",
        "psi_doc_version",
        "manager_state",
        "manager_review_version",
        "manager_latest",
    ),
)
async def psi_plan_registered_current(session, task, ctx) -> bool:
    # «rejected» на последней версии гасит M3a: иначе M3c (возврат составителю)
    # мгновенно перезаводил ревизию — хлопок qa_ready↔psi_review каждый тик
    # (AH-278 16.12; вторая защита — защёлки движка engine.decide_mirror).
    # Новая версия документа от составителя снова открывает M3a.
    if ctx.manager_state == "rejected" and ctx.manager_review_version == ctx.manager_latest:
        return False
    return ctx.psi_plan_ref is not None and ctx.psi_plan_ref >= (ctx.ref_version or 1)


@predicate(
    "psi_manager_approved",
    "«ПСИ-редактор» одобрил последнюю версию документа",
    uses=("manager_state", "manager_review_version", "manager_latest"),
)
async def psi_manager_approved(session, task, ctx) -> bool:
    return ctx.manager_state == "approved" and ctx.manager_review_version == ctx.manager_latest


@predicate(
    "psi_manager_rejected",
    "«ПСИ-редактор» отклонил последнюю версию документа (возврат составителю)",
    uses=("manager_state", "manager_review_version", "manager_latest"),
)
async def psi_manager_rejected(session, task, ctx) -> bool:
    # версионный вердикт: «rejected» относится к той версии, которую ревизовали.
    # Неверсионная форма после возврата истории составителю оставалась истинной
    # и вместе с psi_plan_registered_current гоняла историю qa_ready↔psi_review
    # каждый тик (вторая защита — защёлки движка, engine.decide_mirror)
    return (
        ctx.manager_state == "rejected"
        and ctx.manager_review_version == ctx.manager_latest
        and ctx.manager_latest is not None
    )
