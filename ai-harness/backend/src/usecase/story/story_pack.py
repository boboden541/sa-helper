"""Пакет приёмки истории (СТ FNR-22 4.2.5): пачки проверок области `story`,
записанные на саму историю. Пачка помечается task_check.batch_label:
«предварительное слияние <код ребёнка>» — прогон перед вливанием ребёнка,
«ветка истории» — прогон после вливания; последняя пачка ветки истории —
вход гейта перед ПСИ и блока «Автоматические проверки истории» в ПСИ.

Пока пакет ветки истории исполняется, на историю записана пачка-заглушка
(одна строка с неизвестностью «пакет исполняется»): гейт не открывается
по устаревшей зелёной пачке, и в зеркале нет обращений к git."""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime

import sqlalchemy as sa
from repository.models import TaskCheck
from sqlalchemy.ext.asyncio import AsyncSession

STORY_BRANCH_LABEL = "ветка истории"
PREMERGE_PREFIX = "предварительное слияние"
PENDING_CHECK = "story-pack"
PENDING_TEXT = "пакет приёмки истории исполняется"
PACK_HEADING = "Автоматические проверки истории"
PACK_ABSENT = "absent"


def premerge_label(code: str) -> str:
    return f"{PREMERGE_PREFIX} {code}"[:64]


def batch_ref(batch_id) -> str:
    return f"check:{str(batch_id)[:8]}"


@dataclass
class PackRow:
    check: str
    title: str
    passed: bool
    unknowns: list[str]
    detail: str
    artifacts: dict

    @property
    def green(self) -> bool:
        return self.passed and not self.unknowns

    @property
    def red(self) -> bool:
        """Явный провал (код выхода), не неизвестность."""
        return not self.passed and not self.unknowns


@dataclass
class PackBatch:
    batch_id: uuid.UUID
    label: str
    created_at: datetime
    rows: list[PackRow] = field(default_factory=list)

    @property
    def meta(self) -> dict:
        return (self.rows[0].artifacts or {}) if self.rows else {}

    @property
    def pending(self) -> bool:
        return any(
            r.check == PENDING_CHECK and (r.artifacts or {}).get("pending") for r in self.rows
        )

    @property
    def green(self) -> bool:
        return bool(self.rows) and not self.pending and all(r.green for r in self.rows)

    def by_check(self) -> dict[str, PackRow]:
        return {r.check: r for r in self.rows if r.check != PENDING_CHECK}


async def _batch(session: AsyncSession, story_id, batch_id) -> PackBatch | None:
    rows = (
        await session.execute(
            sa.select(TaskCheck)
            .where(TaskCheck.task_id == story_id, TaskCheck.batch_id == batch_id)
            .order_by(TaskCheck.created_at, TaskCheck.check)
        )
    ).scalars()
    rows = list(rows)
    if not rows:
        return None
    return PackBatch(
        batch_id=batch_id,
        label=rows[0].batch_label or "",
        created_at=rows[0].created_at,
        rows=[
            PackRow(
                check=r.check,
                title=r.title,
                passed=r.passed,
                unknowns=list(r.unknowns or []),
                detail=r.detail or "",
                artifacts=dict(r.artifacts or {}),
            )
            for r in rows
        ],
    )


async def latest_batch(
    session: AsyncSession,
    story_id,
    label: str | None = None,
    prefix: str | None = None,
    skip_pending: bool = False,
) -> PackBatch | None:
    """Последняя пачка истории с меткой label (или с префиксом метки)."""
    query = sa.select(TaskCheck.batch_id, sa.func.max(TaskCheck.created_at).label("at")).where(
        TaskCheck.task_id == story_id, TaskCheck.batch_label.is_not(None)
    )
    if label is not None:
        query = query.where(TaskCheck.batch_label == label)
    if prefix is not None:
        query = query.where(TaskCheck.batch_label.startswith(prefix))
    ids = (
        await session.execute(query.group_by(TaskCheck.batch_id).order_by(sa.desc("at")).limit(20))
    ).all()
    for batch_id, _at in ids:
        batch = await _batch(session, story_id, batch_id)
        if batch is None or (skip_pending and batch.pending):
            continue
        return batch
    return None


async def has_pack(session: AsyncSession, story_id) -> bool:
    """У истории исполнялся пакет приёмки (есть помеченные пачки)."""
    found = (
        await session.execute(
            sa.select(TaskCheck.id)
            .where(TaskCheck.task_id == story_id, TaskCheck.batch_label.is_not(None))
            .limit(1)
        )
    ).scalar_one_or_none()
    return found is not None


async def story_pack_state(session: AsyncSession, story_id) -> str:
    """Факт для гейта перед ПСИ: absent | green:<пачка> | red:<пачка> | pending:<пачка>."""
    if not await has_pack(session, story_id):
        return PACK_ABSENT
    batch = await latest_batch(session, story_id, label=STORY_BRANCH_LABEL)
    if batch is None:
        return "pending:none"
    if batch.pending:
        return f"pending:{batch.batch_id}"
    return f"{'green' if batch.green else 'red'}:{batch.batch_id}"


def failed_titles(batch: PackBatch | None, limit: int = 8) -> list[str]:
    if batch is None:
        return []
    out = []
    for r in batch.rows:
        if r.green:
            continue
        reason = "; ".join(r.unknowns)[:120] if r.unknowns else ""
        out.append(f"{r.title}" + (f" (неизвестно: {reason})" if reason else ""))
    return out[:limit]


def _mark(row: PackRow) -> str:
    if row.green:
        return "✓"
    return "?" if row.unknowns else "✗"


def pack_block_md(batch: PackBatch) -> str:
    """Блок преамбулы ПСИ (4.1.5 п. 3, 4.2.5 п. 6): формирует демон, не составитель."""
    rows = [r for r in batch.rows if r.check != PENDING_CHECK]
    passed = sum(1 for r in rows if r.green)
    when = batch.created_at.strftime("%Y-%m-%d %H:%M") if batch.created_at else ""
    lines = [
        f"## {PACK_HEADING}",
        "",
        f"Блок вставлен конвейером по последней пачке проверок ветки истории "
        f"{batch_ref(batch.batch_id)} ({when} UTC): пройдено {passed} из {len(rows)}.",
        "",
    ]
    for r in rows:
        crit = (r.artifacts or {}).get("criterion")
        line = f"- {_mark(r)} {r.title}" + (f" — {crit}" if crit else "")
        if r.unknowns:
            line += f": неизвестность — {'; '.join(r.unknowns)[:160]}"
        elif not r.passed and r.detail:
            line += f": {r.detail.strip().splitlines()[-1][:160]}"
        lines.append(line)
    return "\n".join(lines)


_BLOCK_RE = re.compile(rf"^##\s+{PACK_HEADING}\s*$.*?(?=^##\s|\Z)", re.M | re.S)


def strip_pack_block(preamble_md: str | None) -> str | None:
    """Блок, написанный составителем, не принимается — его заменяет демон."""
    if not preamble_md:
        return preamble_md
    return _BLOCK_RE.sub("", preamble_md).strip() or None


async def psi_preamble_with_pack(
    session: AsyncSession, story, sections: list[dict], preamble_md: str | None
) -> str | None:
    """Преамбула версии ПСИ: блок составителя снимается, утверждения о
    проверках проверяются (4.1.5), блок результатов вставляет конвейер из
    последней пачки ветки истории (4.2.5 п. 6). Пакета нет — блока нет."""
    from usecase.story.psi_claims import reject_unlinked_automated_claims

    own = strip_pack_block(preamble_md)
    await reject_unlinked_automated_claims(session, story, sections, own)
    batch = await latest_batch(session, story.id, label=STORY_BRANCH_LABEL, skip_pending=True)
    if batch is None:
        return own
    block = pack_block_md(batch)
    return f"{own}\n\n{block}" if own else block
