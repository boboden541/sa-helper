"""Движок переходов — единственная точка правил flow (СТ §4.2.1).

Чистые функции без IO: юзкейсы загружают граф и данные гейтов, движок решает.
Правила едины для человека через API, агента из демона и правил автомата (ФТ-ah-26…29).
"""

from __future__ import annotations

from dataclasses import dataclass, field

from domain.mirroring.predicates import REGISTRY
from domain.transition.graph import ACTIVE_STATUSES, GATE_LABELS, FlowGraph

# Коды отказов движка (попадают в task_run.reason_code / TransitionDenied.code,
# миграция 0013): планировщик демона и targeted-retry решают по коду, а не
# подстроками в тексте причины — смена формулировки больше не меняет семантику.
NO_EDGE = "no_edge"
NO_STATUS = "no_status"
RUNNER_AUTO = "runner_auto"  # ребро не автоматическое
RUNNER_AGENT = "runner_agent"  # исполнитель ребра не агент
AGENT_NOT_ASSIGNED = "agent_not_assigned"
AGENT_CANCEL = "agent_cancel"  # агент не может отменять задачи
AGENT_TERMINAL = "agent_terminal"  # из терминального статуса агенту хода нет
LINKS_BLOCKED = "links_blocked"  # жёсткая связь blocked_by открыта
PSI_FAILED = "psi_failed"  # непройденные пункты ПСИ
PLAN_STALE = "plan_stale"  # план не заверен текущей версией эталона
CHECKLIST_NOT_CREATED = "checklist_not_created"
CHECKLIST_NOT_CLOSED = "checklist_not_closed"
CHECKLIST_FAILED = "checklist_failed"
ARTIFACT_MISSING = "artifact_missing"
CHECK_FAILED = "check_failed"  # программные проверки (сборка/тесты) не пройдены
EVIDENCE_MISMATCH = "evidence_mismatch"  # ссылки-доказательства не резолвятся
UNKNOWNS_OPEN = "unknowns_open"  # открытые неизвестности высокой важности
PROTECTED_DELETED = "protected_deleted"  # ветка истории удаляет защищённые файлы


@dataclass(frozen=True)
class Subject:
    kind: str  # human | agent | eve | auto
    user_id: str | None = None
    # статусы, на которых агент назначен в матрице (для kind='agent')
    assigned_statuses: frozenset[str] = frozenset()


@dataclass(frozen=True)
class ChecklistState:
    exists: bool = False
    total: int = 0
    open: int = 0
    failed: int = 0
    # пункты «не выполнено» с причиной — в текст отказа гейта (FNR-22 4.1.1)
    not_done: tuple[str, ...] = ()


@dataclass(frozen=True)
class GateData:
    """Данные гейтов задачи на момент решения."""

    checklists: dict[str, ChecklistState] = field(default_factory=dict)
    open_blockers: tuple[tuple[str, ...], ...] = ()  # (code, title[, причина])
    artifacts: dict[str, bool] = field(default_factory=dict)  # kind -> present
    psi_failed: int = 0  # непройденные пункты ПСИ истории
    # план не заверен текущей версией эталона: (ref_version, stamp) —
    # версионирование эталона, решение владельца 03.11.2026. None — план свеж
    plan_stale: tuple[int, int] | None = None
    # внешние оракулы (миграция 0021): последняя пачка программных проверок,
    # утверждения последнего отчёта с битыми ссылками, открытые неизвестности
    failed_checks: tuple[tuple[str, str], ...] = ()  # (check, title)
    mismatched_claims: int = 0
    claims_enforced: bool = True  # FNR-21 FR-3.3: strict vs warn-режим claims
    open_unknowns: int = 0
    # образцы открытых неизвестностей «id: текст» — в причине отказа агенту
    # (число без записей нельзя было закрыть: полный текст для хэша агент
    # не видел, и «открытых: 3» висели вечно через 5 прогонов)
    unknown_samples: tuple[str, ...] = ()
    # СТ FNR-22 4.6.6 п.4: защищённые файлы (.claude/**), которые ветка истории
    # удаляет относительно базы — переход в «Готово» (готовность к PR) закрыт
    protected_deletions: tuple[str, ...] = ()


@dataclass(frozen=True)
class Decision:
    allowed: bool
    reason: str = ""
    # машиночитаемый код отказа (см. константы ниже): планировщик демона и
    # targeted-retry решают по коду, не подстроками текста (анализ 03.11.2026)
    code: str = ""


def _reason_checklist_not_created(gate: str) -> str:
    return f"{GATE_LABELS[gate]} не создан — этап не начат"


def _auto_mirror_hint(when: tuple[str, ...]) -> str:
    """Подсказка в отказе агенту на auto-ребре (AH-197): переход выполнит
    автозеркало — имена и человекочитаемые описания условий из REGISTRY
    (mirroring/predicates.py). Незарегистрированное имя в when выводится голым
    именем (REGISTRY.get, не [n]): подсказка не должна падать на конфигурации flow.
    """
    parts = []
    for name in when:
        p = REGISTRY.get(name)
        parts.append(f"{p.name} ({p.description})" if p else name)
    return (
        "переход выполнит автозеркало при выполнении условия(й) "
        + ", ".join(parts)
        + "; предложение не нужно — создай/активируй детей и дождись автозеркала"
    )


def _reason_checklist_closed(state: ChecklistState, gate: str) -> tuple[str, str]:
    """Человекочитаемая причина + машиночитаемый код отказа гейта."""
    if state.open:
        plural = "пункт" if state.open % 10 == 1 and state.open % 100 != 11 else "пунктов"
        text = f"{GATE_LABELS[gate]}: не закрыто {state.open} {plural}"
        if state.not_done:
            text += "; не выполнено: " + "; ".join(state.not_done[:5])
        return (text, CHECKLIST_NOT_CLOSED)
    return (f"{GATE_LABELS[gate]}: есть неуспешные пункты ({state.failed})", CHECKLIST_FAILED)


def _checklist_state_is_closed(state: ChecklistState) -> bool:
    return state.exists and state.total > 0 and state.open == 0 and state.failed == 0


def check_edge(
    graph: FlowGraph, current: str, target: str, subject: Subject, gates: GateData
) -> Decision:
    """Решение по конкретному ребру: права субъекта, затем гейты (порядок СТ §4.2.1)."""
    edge = graph.edge(current, target)
    if edge is None:
        from_status = graph.status(current)
        to_status = graph.status(target)
        if to_status is None:
            return Decision(False, f"Статус «{target}» не существует в flow задачи", code=NO_STATUS)
        return Decision(
            False,
            "Переход не предусмотрен flow: "
            f"«{from_status.label if from_status else current}» → «{to_status.label}»",
            code=NO_EDGE,
        )

    # --- права субъекта (матрица прав, постановка «Права субъектов») ---
    if subject.kind == "auto":
        # auto_or_agent — «Автоматом или ручное вмешательство»: автомат вправе
        # исполнять такие рёбра детерминированными правилами (возврат из
        # blocked после снятия блокера и т.п.); иначе подпись flow врала
        if edge.runner not in ("auto", "auto_or_agent"):
            return Decision(
                False, f"Ребро не помечено как автоматическое ({edge.runner})", code=RUNNER_AUTO
            )
    elif subject.kind == "agent":
        if current not in subject.assigned_statuses:
            return Decision(
                False,
                f"Агент не назначен на статус «{current}» — переход отклонён",
                code=AGENT_NOT_ASSIGNED,
            )
        if edge.runner not in ("agent", "auto_or_agent"):
            reason = f"Переход недоступен агенту: исполнитель ребра — {edge.runner}"
            # AH-197: подсказка только для runner=auto (семантика решения и код
            # отказа RUNNER_AGENT не меняются — потребители решают по коду);
            # для runner=human текст прежний
            if edge.runner == "auto":
                if edge.when:
                    reason += ": " + _auto_mirror_hint(edge.when)
                else:
                    reason += ": переход выполнит автомат"
            return Decision(False, reason, code=RUNNER_AGENT)
        if target == "canceled":
            return Decision(False, "Агент не может отменять задачи", code=AGENT_CANCEL)
        if graph.status(current).is_terminal:
            return Decision(
                False, "Агент не может переводить из терминального статуса", code=AGENT_TERMINAL
            )
    # human / eve: любые валидные рёбра (Eve приравнена к человеку)

    # --- гейты (ФТ-ah-9): жёсткие связи, ПСИ, чеклисты, артефакты ---
    if edge.cond_links and target in ACTIVE_STATUSES and gates.open_blockers:
        code, title = gates.open_blockers[0][:2]
        why = gates.open_blockers[0][2] if len(gates.open_blockers[0]) > 2 else "не закрыта"
        return Decision(
            False, f"жёсткая связь blocked by {code} — «{title}» {why}", code=LINKS_BLOCKED
        )

    if target == "done" and gates.plan_stale:
        ref, stamp = gates.plan_stale
        return Decision(
            False,
            "план не соответствует текущему эталону "
            f"(заверен v{stamp}, эталон v{ref}) — "
            "актуализируй план и заверь его заново",
            code=PLAN_STALE,
        )
    if target == "done" and gates.psi_failed:
        return Decision(
            False,
            f"прогон ПСИ не пройден полностью: {gates.psi_failed} пунктов «не пройден»",
            code=PSI_FAILED,
        )
    if target == "done" and gates.protected_deletions:
        files = gates.protected_deletions
        shown = ", ".join(files[:5]) + (f" (и ещё {len(files) - 5})" if len(files) > 5 else "")
        return Decision(
            False,
            "ветка истории удаляет относительно базы защищённые файлы правил агентов: "
            f"{shown} — верни их из базы (git checkout <база> -- <путь>) или укажи "
            "задуманное удаление строкой «Удаляет: <путь>» в постановке",
            code=PROTECTED_DELETED,
        )

    # --- внешние оракулы: работу агента проверяет программа, не его отчёт ---
    if subject.kind == "agent" and _is_forward(graph, current, target):
        if gates.failed_checks:
            names = ", ".join(title for _check, title in gates.failed_checks[:5])
            return Decision(
                False,
                "программные проверки не пройдены: "
                f"{names} — исправь и запусти harness_check перед переходом",
                code=CHECK_FAILED,
            )
        if gates.mismatched_claims and gates.claims_enforced:
            plural = "утверждения" if gates.mismatched_claims % 10 in (2, 3, 4) else "утверждений"
            return Decision(
                False,
                f"доказательства не подтвердились: {gates.mismatched_claims} {plural} "
                "ссылаются на несуществующие файлы, строки или цитаты — "
                "приведи верные ссылки (file:line) в claims отчёта",
                code=EVIDENCE_MISMATCH,
            )
    if target == "done" and gates.open_unknowns:
        samples = "; ".join(gates.unknown_samples[:3])
        more = (
            f" (и ещё {gates.open_unknowns - len(gates.unknown_samples)})"
            if gates.open_unknowns > len(gates.unknown_samples)
            else ""
        )
        return Decision(
            False,
            "открыты неизвестности высокой важности: "
            f"{gates.open_unknowns} — {samples}{more}. Закрой по id (unknowns "
            "отчёта со status=resolved и resolution — чем закрыта запись) "
            "или снимет человек в карточке",
            code=UNKNOWNS_OPEN,
        )

    if edge.cond_checklist:
        decision = _check_gates(graph, edge, current, target, gates)
        if decision is not None:
            return decision

    if edge.cond_artifact:
        from domain.transition.graph import ARTIFACT_KINDS

        kind = ARTIFACT_KINDS.get(current)
        if kind and not gates.artifacts.get(kind, False):
            return Decision(False, "не заполнен артефакт этапа", code=ARTIFACT_MISSING)

    return Decision(True)


# Порядок стадий для определения направления перехода (вперёд/назад)
STAGE_ORDER = {
    "pending": 0,
    "backlog": 1,
    "todo": 2,
    "in_progress": 3,
    "review_ready": 4,
    "in_review": 4,
    "qa_ready": 5,
    "in_testing": 5,
    "done": 6,
}
ESCAPE_STATUSES = frozenset({"blocked", "canceled"})


# класс стадии (ФНР-16) задаёт порядок: номера статусов в версиях flow идут по
# алфавиту (done раньше in_testing), и «вперёд» по ним пропускало гейт проверок
# на финальном переходе «На тестировании → Готово»
_KIND_RANK = {"decomposition": 0, "work": 1, "review": 2, "acceptance": 3, "closed": 4}


def _stage_rank(graph: FlowGraph, key: str) -> int | None:
    status = graph.status(key)
    kind = status.kind if status is not None else None
    return _KIND_RANK.get(kind) if kind else None


def _is_forward(graph: FlowGraph, current: str, target: str) -> bool:
    """Вперёд по классу стадии (escape-статусы и возвраты — не вперёд); внутри
    одного класса и без класса у одного из статусов — по порядку статусов версии."""
    dst = graph.status(target)
    if dst is None or dst.is_blocking or target in ESCAPE_STATUSES:
        return False
    src_rank, dst_rank = _stage_rank(graph, current), _stage_rank(graph, target)
    if src_rank is not None and dst_rank is not None and src_rank != dst_rank:
        return dst_rank > src_rank
    return graph.stage_position(target) > graph.stage_position(current)


def _check_gates(
    graph: FlowGraph, edge, current: str, target: str, gates: GateData
) -> Decision | None:
    """Чеклист-гейты (ФТ-ah-9). Семантика:
    - уход в blocked/canceled — без проверок (единственный выход с незакрытым чеклистом);
    - выход из статуса с гейтом вперёд: чеклист создан и закрыт без failed
      (для todo — только создан: декомпозиция завершена, работа впереди);
    - вход в работу (in progress) — чеклист этапа создан («взять в работу нельзя», AC-4.2.1.1);
    - автоматические рёбра не проверяют «создан» (автомат не составляет чеклисты,
      иначе зеркалирование M3 блокировалось бы пустым чеклистом тестировщика).
    """
    src = graph.status(current)
    dst = graph.status(target)
    # canceled/blocked — всегда разрешены как вход (escape-статусы), условия
    # «canceled как терминальный» были дублем этого правила
    if dst.key in ESCAPE_STATUSES:
        return None

    stage_from = STAGE_ORDER.get(src.key, 0)
    stage_to = STAGE_ORDER.get(dst.key, 0)
    forward = stage_to > stage_from

    def state_of(gate: str) -> ChecklistState:
        return gates.checklists.get(gate, ChecklistState())

    if forward and src.checklist_gate:
        state = state_of(src.checklist_gate)
        if not state.exists or state.total == 0:
            # absent/empty checklist — honest "not created" instead of
            # "0 items not closed" (bug from the owner)
            reason = _reason_checklist_not_created(src.checklist_gate)
            if src.key == "todo":
                reason += " — decomposition not done"
            return Decision(False, reason, code=CHECKLIST_NOT_CREATED)
        if not _checklist_state_is_closed(state):
            reason_c, code = _reason_checklist_closed(state, src.checklist_gate)
            return Decision(False, reason_c, code=code)

    if edge.runner != "auto" and dst.key == "in_progress" and dst.checklist_gate:
        state = state_of(dst.checklist_gate)
        if not state.exists or state.total == 0:
            return Decision(
                False, _reason_checklist_not_created(dst.checklist_gate), code=CHECKLIST_NOT_CREATED
            )

    if (
        forward
        and edge.runner != "auto"
        and dst.key == "in_review"
        and dst.checklist_gate
        and graph.status("review_ready") is not None
    ):
        state = state_of(dst.checklist_gate)
        if not state.exists or state.total == 0:
            return Decision(
                False, _reason_checklist_not_created(dst.checklist_gate), code=CHECKLIST_NOT_CREATED
            )

    return None


def allowed_targets(
    graph: FlowGraph, current: str, subject: Subject, gates: GateData
) -> dict[str, Decision]:
    """Все рёбра из текущего статуса с решениями — для карточки и DnD-подсветки."""
    return {
        e.to_status: check_edge(graph, current, e.to_status, subject, gates)
        for e in graph.edges_from(current)
    }


def check_force(
    graph: FlowGraph, current: str, target: str, subject: Subject, reason: str | None
) -> Decision:
    """Форс: только человек (Eve приравнена), причина обязательна (ФТ-ah-28)."""
    if subject.kind not in ("human", "eve"):
        return Decision(False, "Форс-переход доступен только человеку", code="force_not_human")
    if not (reason or "").strip():
        return Decision(False, "Причина форс-перехода обязательна", code="force_reason_required")
    if graph.status(target) is None:
        return Decision(False, f"Статус «{target}» не существует в flow задачи", code=NO_STATUS)
    return Decision(True)
