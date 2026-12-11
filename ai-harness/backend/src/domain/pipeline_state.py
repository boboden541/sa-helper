"""Единый расчёт состояния конвейера проекта (СТ FNR_17 §4.1.2).

Раньше ответ «можно ли запускать задачи проекта» давался в трёх местах
по-разному: фронт проверял диск при каждом запросе (usecase/settings/pipeline.py),
отбор демона смотрел только архив (daemon/scheduler/launch.py), глобальная пауза
читалась отдельно. Одна чистая функция: по хранимому состоянию проекта (пауза,
архив, состояние пути — пишут 4.2.1/4.5.1) возвращает признаки, блокировку запуска
и перечень причин в фиксированном порядке «пауза, архив, путь».

Только данные: ФС не трогаем (состояние пути читается как сохранённое), глобальную
паузу daemon.paused в расчёт не включаем — демон проверяет её отдельно
(daemon/scheduler/launch.py). unknown («путь не проверен») и ok запуск не
блокируют — поведение как до доработки (СТ §4.1.2.2 п.3–4).

Машино-коды причин СТ не закрепляет (закреплён только порядок) — рекомендация
плана AH-281: paused / archived / path; человекочитаемые тексты строят потребители.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime

# Состояния пути, блокирующие запуск задач проекта (СТ §4.1.2.2 п.2);
# ok и unknown — не блокируют (п.3–4)
PATH_BLOCKING: frozenset[str] = frozenset({"missing", "readonly"})

REASON_PAUSED = "paused"
REASON_ARCHIVED = "archived"
REASON_PATH = "path"


@dataclass(frozen=True, slots=True)
class ProjectConveyorState:
    """Состояние конвейера одного проекта (СТ §4.1.2.2 п.1)."""

    paused: bool  # признак «на паузе»
    archived: bool  # признак «в архиве»
    path_status: str  # состояние пути как хранится: ok|missing|readonly|unknown
    blocked: bool  # запуск задач проекта заблокирован
    reasons: tuple[str, ...]  # причины блокировки в порядке «пауза, архив, путь»

    @property
    def path_blocked(self) -> bool:
        """Путь недоступен (missing|readonly) — помимо блокировки даёт
        предупреждение потребителю (например kind project_path_unavailable у 4.5.2)."""
        return self.path_status in PATH_BLOCKING


def project_conveyor_state(
    paused: bool, is_archived: bool, path_status: str
) -> ProjectConveyorState:
    """Чистый расчёт по хранимым признакам проекта (без базы и ФС).

    blocked ⟺ пауза ИЛИ архив ИЛИ path_status ∈ {missing, readonly}
    (СТ §4.1.2.2 п.2); причины в фиксированном порядке «пауза, архив, путь» (п.5).
    """
    reasons: list[str] = []
    if paused:
        reasons.append(REASON_PAUSED)
    if is_archived:
        reasons.append(REASON_ARCHIVED)
    if path_status in PATH_BLOCKING:
        reasons.append(REASON_PATH)
    return ProjectConveyorState(
        paused=bool(paused),
        archived=bool(is_archived),
        path_status=path_status,
        blocked=bool(reasons),
        reasons=tuple(reasons),
    )


@dataclass(frozen=True, slots=True)
class ProjectConveyorSnapshot:
    """Строка снапшота по всем проектам: кто проект + рассчитанное состояние.

    Хранится отдельно от чистого расчёта: идентичность проекта нужна обоим
    потребителям (4.2.2 — отбор по project_id, 4.5.2 — выдача mnemonic/name).
    """

    id: uuid.UUID
    mnemonic: str
    name: str
    state: ProjectConveyorState
    path_checked_at: datetime | None  # когда демон последний раз проверял путь
    path_detail: str | None  # техническая деталь состояния пути
