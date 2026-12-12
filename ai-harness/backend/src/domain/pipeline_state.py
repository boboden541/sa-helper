"""Единый расчёт состояния конвейера: проект и демон (СТ FNR_17 §4.1.2, §4.5.2).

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

Здесь же (§4.5.2) чистые функции живости демона по пульсу daemon:heartbeat и
эффективного срока ожидания при остановке daemon.stop_grace_seconds — тот же
конвейер, без БД и ФС; потребители — API (usecase/settings/pipeline.py) и демон.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timezone

# Состояния пути, блокирующие запуск задач проекта (СТ §4.1.2.2 п.2);
# ok и unknown — не блокируют (п.3–4)
PATH_BLOCKING: frozenset[str] = frozenset({"missing", "readonly"})

REASON_PAUSED = "paused"
REASON_ARCHIVED = "archived"
REASON_PATH = "path"

# Порог живости демона в секундах: тот же, что healthcheck контейнера демона
# (docker-compose.yml, test: age > 150 → unhealthy) — СТ §4.5.2.2 п.5
DAEMON_ALIVE_THRESHOLD_SECONDS = 150

# Эффективный дефолт срока ожидания агента при остановке: нечисловое/отрицательное
# значение ключа daemon.stop_grace_seconds демон трактует как дефолт (AH-286,
# daemon/config.py::stop_grace_seconds); API показывает эффективное значение,
# поэтому backend повторяет ту же арифметику локальной константой (импорт из
# daemon/ недопустим: backend-образ не содержит daemon-код)
DEFAULT_STOP_GRACE_SECONDS = 180


def daemon_alive(heartbeat: str | None, *, now: datetime) -> bool:
    """Живость демона по пульсу (СТ §4.5.2.2 п.5, 11–12): возраст ≤ 150 с — жив.

    Значение app_setting daemon:heartbeat — наивная UTC ISO-строка (пишет
    scheduler через to_char 'YYYY-MM-DD"T"HH24:MI:SS.US'); наивное трактуется
    как UTC. Пульса нет (демон ни разу не запускался) и повреждённое значение —
    «не отвечает», ошибки не возникает.
    """
    if not heartbeat:
        return False
    try:
        pulse = datetime.fromisoformat(heartbeat)
    except ValueError:
        return False
    if pulse.tzinfo is None:
        pulse = pulse.replace(tzinfo=timezone.utc)
    return (now - pulse).total_seconds() <= DAEMON_ALIVE_THRESHOLD_SECONDS


def stop_grace_seconds(raw: str | None) -> int:
    """Срок ожидания агента при остановке в секундах (СТ §4.5.2.2 п.8).

    Арифметика демона (daemon/config.py): 0 — сразу принудительная остановка;
    нечисловое или отрицательное значение — дефолт (мусор в app_setting не роняет
    ни тик демона, ни ответ API).
    """
    try:
        value = int(float(raw))  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError):
        return DEFAULT_STOP_GRACE_SECONDS
    if value < 0:
        return DEFAULT_STOP_GRACE_SECONDS
    return value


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
