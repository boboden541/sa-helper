"""Правила честного статуса пункта чеклиста (FNR-22 4.1.1).

Пункт, который агент не выполнил, получает not_done с причиной; гейт считает
его открытым. Пункт done/closed, в тексте которого признано невыполнение
(«следующий прогон», «передано владельцу»), не принимается — так закрывались
непроведённые проверки AH-390 и AH-387.
"""

from __future__ import annotations

import json
import re

import sqlalchemy as sa
from domain.model.validators import DomainError
from sqlalchemy.ext.asyncio import AsyncSession

OPEN_STATUSES = ("todo", "in_progress", "not_done")
REASON_STATUSES = ("not_done", "closed")
REASON_MIN_LEN = 10
REASON_SEP = " — "

DEFERRAL_MARKERS_KEY = "checklist.deferral_markers"
DEFERRAL_MARKERS_DEFAULT = (
    "следующий прогон",
    "следующем прогоне",
    "не выполнял",
    "не проверял",
    "не повторял",
    "передан владельцу",
    "передана владельцу",
    "вне обязательного объёма",
    "частично",
)

_STATUS_MAP = {
    "todo": "todo",
    "pending": "todo",
    "open": "todo",
    "in_progress": "in_progress",
    "active": "in_progress",
    "done": "done",
    "completed": "done",
    "closed": "closed",
    "failed": "failed",
    "blocked": "failed",
    "not_done": "not_done",
    "deferred": "not_done",
    "skipped": "not_done",
    "postponed": "not_done",
    "later": "not_done",
    "manual": "not_done",
    "owner": "not_done",
}
_ALLOWED_HINT = "todo, in_progress, done, failed, closed (с reason), not_done (с reason)"


class ChecklistRejected(DomainError, ValueError):
    """Отказ записи пункта: и 400 в API (DomainError), и текст агенту (ValueError)."""


def norm_status(raw) -> str:
    """Статус агента → канон; пусто — todo; неизвестное — отказ, а не молчаливый todo."""
    value = str(raw or "todo").strip().lower()
    status = _STATUS_MAP.get(value)
    if status is None:
        raise ChecklistRejected(f"неизвестный статус пункта «{raw}»; допустимо: {_ALLOWED_HINT}")
    return status


def split_reason(text: str, status: str | None) -> tuple[str, str | None]:
    """«текст — причина» → (текст, причина) для not_done/closed; иначе как есть."""
    if status not in REASON_STATUSES:
        return text, None
    head, sep, tail = text.rpartition(REASON_SEP)
    if sep and head.strip() and tail.strip():
        return head.strip(), tail.strip()
    return text, None


def _fold(value: str) -> str:
    return value.lower().replace("ё", "е")


def marker_hit(value: str, markers) -> str | None:
    """Первый маркер отложенного в тексте (по границам слов, регистр и ё не важны)."""
    folded = _fold(value or "")
    for marker in markers:
        pattern = r"(?<!\w)" + r"\s+".join(map(re.escape, _fold(marker).split())) + r"(?!\w)"
        if re.search(pattern, folded):
            return marker
    return None


def _short(text: str) -> str:
    text = (text or "").strip()
    return text if len(text) <= 60 else text[:59] + "…"


def check_item(status: str, text: str, reason, markers, *, scan_text: bool = True) -> str | None:
    """Проверка пункта агента; возвращает причину для записи (None — не нужна).
    scan_text=False — текст не прислан в этом вызове (план писал другой автор):
    маркеры ищутся только в причине, чтобы «частично заполненная форма» в
    формулировке шага не считалась признанием."""
    raw_reason = str(reason or "").strip()
    if status in ("done", "closed"):
        hit = marker_hit(f"{text if scan_text else ''}\n{raw_reason}", markers)
        if hit:
            raise ChecklistRejected(
                f"пункт «{_short(text)}» признаёт невыполнение («{hit}»): поставь "
                "status=not_done с reason — почему не выполнено"
            )
    if status not in REASON_STATUSES:
        return None
    if len(raw_reason) < REASON_MIN_LEN:
        what = "почему не выполнено" if status == "not_done" else "почему неактуален"
        raise ChecklistRejected(
            f"пункт «{_short(text)}» со статусом {status}: укажи reason — {what} "
            f"(не короче {REASON_MIN_LEN} символов)"
        )
    return raw_reason


async def deferral_markers(session: AsyncSession) -> tuple[str, ...]:
    """Маркеры из настройки checklist.deferral_markers (JSON-массив строк); мусор — дефолт."""
    from repository.models import AppSetting

    value = (
        await session.execute(
            sa.select(AppSetting.value).where(AppSetting.key == DEFERRAL_MARKERS_KEY)
        )
    ).scalar_one_or_none()
    if value:
        try:
            parsed = json.loads(value)
        except (TypeError, ValueError):
            parsed = None
        if isinstance(parsed, list):
            markers = tuple(str(m).strip() for m in parsed if str(m).strip())
            if markers:
                return markers
    return DEFERRAL_MARKERS_DEFAULT


def check_update(upd: dict, markers) -> tuple[str, str | None]:
    """Пункт checklist_updates отчёта → (статус, причина) по тем же правилам.
    План ПСИ (kind=psi) — шаги владельца и составителя: маркеры не применяются."""
    status = norm_status(upd.get("new_status"))
    text = str(upd.get("text") or "")
    scan = () if upd.get("checklist_kind") == "psi" else markers
    label = text or f"№{upd.get('item_position')}"
    return status, check_item(status, label, upd.get("reason"), scan, scan_text=bool(text))


async def check_report_updates(session: AsyncSession, updates) -> str | None:
    """checklist_updates отчёта по тем же правилам; текст первой ошибки или None."""
    markers = await deferral_markers(session)
    for upd in updates or []:
        if not isinstance(upd, dict) or upd.get("new_status") in (None, ""):
            continue
        try:
            check_update(upd, markers)
        except ChecklistRejected as err:
            return f"checklist_updates: {err.message}"
    return None
