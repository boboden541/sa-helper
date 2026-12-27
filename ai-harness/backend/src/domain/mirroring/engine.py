"""ФНР-16: универсальный движок автозеркала.

Вместо литеральных правил M1–M6 — рёбра flow с `when` (список имён предикатов).
Порядок применения: «побеждает отражающее более раннюю стадию» — рёбра
упорядочены по позиции статуса-цели (graph.auto_when_edges_from).
Имена правил M1–M6 сохраняются в `rule_code` рёбер: хроники и методологии
не меняются. Escape-рёбра (в blocked/canceled) гейтятся только человеком —
`when` на них не ставится (урок VITRINA-1).

Защита от циклов (decide_mirror): предикаты — условия СОСТОЯНИЯ, и пара рёбер
«туда/обратно» с одновременно истинными условиями гоняла задачу по кругу
каждый тик. Защёлка на ребро хранит отпечаток фактов последнего применения
(sha256 по `when` и полям MirrorCtx, которые читают его предикаты —
Predicate.uses) и не даёт применить ребро повторно, пока факты те же; факт
«уходил и вернулся» ловит armed: отпечаток пересчитывается на каждом тике,
расхождение с сохранённым перезаряжает защёлку — легитимный повтор
(например переоткрытие того же бага) проходит.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import TYPE_CHECKING

from domain.mirroring import predicates
from domain.transition.graph import load_graph

if TYPE_CHECKING:
    from repository.models import Task
    from sqlalchemy.ext.asyncio import AsyncSession

    from domain.mirroring.ctx import MirrorCtx
    from domain.transition.graph import Edge


@dataclass
class MirrorDecision:
    """Решение движка по первому подходящему авто-ребру от текущего статуса."""

    rule_code: str
    to_status: str
    from_status: str
    fingerprint: str
    blocked: bool = False  # защёлка не перезаряжена — применять нельзя


def edge_fingerprint(edge: "Edge", ctx: "MirrorCtx") -> str:
    """Отпечаток фактов ребра: when + значения только используемых предикатами
    полей ctx. Неизвестное поле (ctx от другой версии кода) — как None."""
    names = tuple(sorted(edge.when))
    used: set[str] = set()
    for name in names:
        p = predicates.REGISTRY.get(name)
        if p:
            used.update(p.uses)
    payload = {"when": list(names)}
    for field in sorted(used):
        payload[field] = getattr(ctx, field, None)
    raw = json.dumps(payload, sort_keys=True, default=str, ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


async def decide_mirror(
    session: "AsyncSession",
    task: "Task",
    flow_version_id,
    ctx: "MirrorCtx",
    latches: dict | None = None,
) -> MirrorDecision | None:
    """Решение с учётом защёлок: blocked=True — ребро подходило, но уже
    применялось при тех же фактах (и не перезаряжено). latches — словарь
    задачи task.auto_latches {ключ_ребра: {fp, armed, notified}}."""
    graph = await load_graph(session, flow_version_id)
    if _manual_block(task, ctx):
        return None
    for edge in graph.auto_when_edges_from(task.status_key):
        if not await predicates.satisfied(session, task, ctx, edge.when):
            continue
        fp = edge_fingerprint(edge, ctx)
        key = f"{edge.from_status}->{edge.to_status}"
        latch = (latches or {}).get(key)
        blocked = bool(latch) and latch.get("fp") == fp and not latch.get("armed")
        return MirrorDecision(
            rule_code=edge.rule_code or "",
            to_status=edge.to_status,
            from_status=edge.from_status,
            fingerprint=fp,
            blocked=blocked,
        )
    return None


async def recharge_latches(graph, ctx: "MirrorCtx", latches: dict | None) -> dict:
    """Перезарядка: для сохранённых защёлок отпечаток пересчитывается по
    текущим фактам; расхождение — armed=True (факты уходили и вернулись).
    Возвращает НОВЫЙ словарь (JSONB-мутация in-place не отслеживается)."""
    if not latches:
        return {}
    by_key = {
        f"{e.from_status}->{e.to_status}": e for e in graph.edges if e.runner == "auto" and e.when
    }
    out: dict = {}
    for key, latch in latches.items():
        edge = by_key.get(key)
        if edge is None:
            out[key] = latch  # ребро исчезло из flow — не трогаем, чистит сброс
            continue
        fp_now = edge_fingerprint(edge, ctx)
        if fp_now != latch.get("fp"):
            out[key] = {**latch, "fp": fp_now, "armed": True}
        else:
            out[key] = latch
    return out


async def find_mirror_transition(
    session: "AsyncSession", task: "Task", flow_version_id, ctx: "MirrorCtx"
) -> tuple[str, str] | None:
    """(rule_code, to_status) первого допустимого авто-ребра или None.

    Один вызов — максимум один переход (остальное — следующий тик).
    Без защёлок: золотой эталон и старые вызовы."""
    graph = await load_graph(session, flow_version_id)
    if _manual_block(task, ctx):
        return None
    for edge in graph.auto_when_edges_from(task.status_key):
        if await predicates.satisfied(session, task, ctx, edge.when):
            return (edge.rule_code or "", edge.to_status)
    return None


def _manual_block(task, ctx) -> bool:
    """Ручную блокировку человека снимает только человек (FNR-22 4.2.3 п.4):
    авто-рёбра из blocked (M1 «есть активный ребёнок», M2) её не трогают."""
    blocked = task.status_key in predicates.CHILD_BLOCKED
    return blocked and ctx.blocked_rule == predicates.MANUAL_BLOCK
