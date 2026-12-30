"""Контракт отчёта агента и его парсер (вынесено из agent_runner.py —
лимит 800 строк, scripts/check_file_length.py). Реэкспортируется из
agent_runner — демон и тесты импортируют как прежде."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

from domain.verification.citations import parse_unknowns


@dataclass
class RunReport:
    status: str  # success | failed | blocked
    summary_md: str = ""
    checklist_updates: list[dict] = field(default_factory=list)
    artifact_md: str | None = None
    artifact_kind: str | None = None
    proposed_transition: dict | None = None  # {"to": "...", "reason": "..."}
    relations_updates: list[dict] = field(default_factory=list)
    questions: list[str] = field(default_factory=list)
    comments: list[str] = field(default_factory=list)  # комментарии агента к задаче
    raw: str = ""
    # машиночитаемый код исхода (миграция 0013): timeout_start/work, turns_limit,
    # soft_turns, no_report — планировщик решает по коду, не подстроками текста
    outcome_code: str | None = None
    # утверждения с доказательствами и открытые неизвестности (0021): демон
    # проверяет ссылки программой и хранит результат; гейты читают его
    claims: list[dict] = field(default_factory=list)
    unknowns: list[dict] = field(default_factory=list)
    dossier_path: str | None = None  # каталог документов этапов — сохраняется на задаче
    # подзадачи, которые агент просит создать из отчёта (декомпозиция истории,
    # инцидент AH-185): {title, description_md, priority, type_key}; применяет
    # демон с идемпотентностью по title (reports.py — задача AH-195)
    tasks_create: list[dict] = field(default_factory=list)
    # документ передачи (СТ FNR_17 §4.3.3): заполняется ТОЛЬКО когда прогон
    # остановлен по запросу остановки (4.3.1 ставит stop_requested_at) — демон
    # сохраняет его файлом .harness/handoffs/<код>.md и записью вида handoff.
    # Без стоп-запроса поле игнорируется: отчёт применяется по обычным правилам
    handoff_md: str | None = None
    # стековая операция (СТ FNR_18 4.2.5): легальный запрос операции над живым
    # стеком из отчёта QA конвейерной задачи; исполняет ДЕМОН при пустом
    # конвейере — агент сам живой стек не трогает. {"op": "restart_daemon",
    # "note": "почему"}; неизвестная операция — отказ с записью в хронику
    stack_op: dict | None = None
    # вердикт ПСИ-ревизии (фикс AH-278 16.12): доставляется отчётом прогона
    # вместо POST-а агента в живой контур — дважды упирались в согласие-хук
    # (AH-185, AH-278). Применяет демон на статусе psi_review: флаг
    # psi_manager_approved/rejected открывает авто-рёбра M3b/M3c
    psi_verdict: bool | None = None
    psi_note: str | None = None
    # причина блокировки (AH-379, инцидент AH-377): короткая человеческая причина
    # «что мешает и что нужно от человека». Обязательна при status=blocked
    # (валидация внутри submit_report); гейт blocked берёт её на карточку
    # НАПРЯМУЮ — выжимка из хвоста summary осталась fallback-ом легаси-отчётов
    # без поля (JSON последней строкой, старые раннеры), у которых начало
    # причины обрывалось («…очнице (одна цепочка…»)
    blocked_reason: str | None = None
    # решение по блокировке (0040): короткие подписи вариантов для человека и
    # рекомендованный (текстом или номером) — карточка показывает их кнопками
    choices: list[str] = field(default_factory=list)
    recommended: str | None = None
    # принят инструментом submit_report (проверки содержания пройдены в сессии);
    # False — резервный JSON-канал: демон проверяет содержание при применении
    via_tool: bool = False


from pathlib import Path

# FNR-21 FR-3.1: подробная спецификация контракта вынесена из простыни в коде
# в модульный скилл .claude/skills/harness-contract/SKILL.md (зеркало в образе:
# daemon/runner/harness_contract_skill.md). В каждый прогон инжектится только
# короткая памятка REPORT_CONTRACT_BRIEF (~650 знаков вместо ~7 КБ).
REPORT_CONTRACT_BRIEF = (
    "# Контракт завершения этапа AI-Harness\n"
    "1. Веди чеклист этапа в реальном времени через `mcp__harness__checklist_sync` "
    '(в начале задай план `mode="set"`, по ходу закрывай пункты `mode="update"` → '
    "`in_progress`/`done`).\n"
    "2. Нативные инструменты для файлов (`Read`/`Grep`/`Edit`, не `Bash`); worktree "
    "текущей задачи, `git push` запрещён. Рабочие файлы — ТОЛЬКО в досье задачи "
    "(.harness/plans/<код>/): /tmp ночью прибирается.\n"
    "3. Заверши этап вызовом **`mcp__harness__submit_report`**. ОБЯЗАТЕЛЬНЫ только "
    "`status` + `summary_md`; пустые поля не передавай. При success/blocked обязателен "
    "`comments` (≥1 от первого лица), при blocked ещё `blocked_reason` (1–2 фразы без "
    "жаргона) и комментарий-обращение по разделам (скилл `/harness-contract`). Повторный "
    "отказ той же ошибкой — сразу резервный канал, не ретраи.\n"
    "4. Не предлагай переход по `runner=auto` — его выполнит автозеркало. Редкие "
    "поля (`tasks_create`, `psi_verdict`, `handoff_md`, `stack_op`) — скилл "
    "`/harness-contract`.\n"
    "5. РЕЗЕРВНЫЙ КАНАЛ — полноправная сдача: один JSON-объект последней строкой "
    "ответа без markdown (`status`, `summary_md`, `comments`, можно "
    "`proposed_transition`). Второй одинаковый отказ submit_report — используй его."
)


def load_contract_skill() -> str:
    """Читает полный текст скилла контракта (workspace .claude/skills или копия в образе)."""
    here = Path(__file__).resolve()
    candidates = [
        here.parents[3] / ".claude" / "skills" / "harness-contract" / "SKILL.md",
        here.parent / "harness_contract_skill.md",
    ]
    for path in candidates:
        if path.is_file():
            try:
                return path.read_text(encoding="utf-8")
            except OSError:
                continue
    return REPORT_CONTRACT_BRIEF


# Полный текст контракта (из SKILL.md) — экспортируется для обратной совместимости и тестов
REPORT_CONTRACT = load_contract_skill()


# Признаки «провайдер недоступен» в тексте ошибки SDK/CLI (не вина агента):
# такие сбои не должны сжигать попытки и блокировать задачу (ФТ-ah-35 —
# «массовый отказ провайдера: задачи ждут, не блокируются»; 04.11.2026)
_PROVIDER_DOWN_MARKS = (
    "Can't reach the API server",
    "EAI_AGAIN",
    "ENOTFOUND",
    "ECONNREFUSED",
    "ETIMEDOUT",
    "ECONNRESET",
    "fetch failed",
    "api.anthropic.com",
    "api.z.ai",
    # исчерпание квоты/лимитов провайдера: не вина агента, ретрай сразу
    # бессмыслен — задача ждёт окна квоты (аудит 09.12: 429 помечался
    # runner_error и сжигал попытки)
    "usage limit",
    "rate limit",
    "quota",
    "overloaded",
    "Request rejected (429)",
    " 429 ",
    " 529 ",
    "api_error_status 429",
    "api_error_status 529",
)


def is_provider_unreachable(err_text: str) -> bool:
    """True — ошибка среды/сети провайдера, ретрай бессмыслен прямо сейчас."""
    text = err_text or ""
    return any(mark in text for mark in _PROVIDER_DOWN_MARKS)


def parse_report(text: str) -> RunReport:
    """JSON report extraction; fallback = failed report.

    Scan candidates last-to-first via json.JSONDecoder.raw_decode from each
    '{' position: the old greedy regex broke on any stray braces in agent text.
    Status is validated against the contract.
    """
    dec = json.JSONDecoder()
    for m in reversed(list(re.finditer(r"\{", text))):
        try:
            raw, _end = dec.raw_decode(text, m.start())
        except ValueError:
            continue
        if not isinstance(raw, dict):
            continue
        if raw.get("status") not in ("success", "failed", "blocked"):
            continue
        return _report_from(raw, text)
    # Строгий разбор не удался — частая причина у не-Anthropic моделей
    # (GLM и др.): непэкранированная кавычка/сырой перевод строки внутри
    # длинного поля отчёта. Весь труд агента терять нельзя — мягкое
    # извлечение полей регулярками по последнему JSON-фрагменту.
    lenient = _parse_report_lenient(text)
    if lenient is not None:
        return lenient
    return RunReport(
        status="failed",
        summary_md="агент не вернул отчёт по контракту",
        # классификация «провайдер недоступен» — ТОЛЬКО по тексту исключения
        # среды (except-путь run.py), не по текстам агента: сетевые задачи
        # упоминают ECONNREFUSED/таймауты в своём труде — ложная классификация
        # освобождала попытку и крутила задачу по кругу (анализ 06.11.2026)
        outcome_code="no_report",
        raw=text[-4000:],
    )


_LENIENT_STATUS = re.compile(r'"status"\s*:\s*"(success|failed|blocked)"')
_LENIENT_FIELD_T = r'"{}"\s*:\s*"((?:[^"\\]|\\.)*)"'


def _unjson(s: str) -> str:
    """Разворачивает базовые \\n/\\t/\" в тексте поля."""
    return s.replace("\\r\\n", "\n").replace("\\n", "\n").replace("\\t", "\t").replace('\\"', '"')


def _parse_report_lenient(text: str) -> RunReport | None:
    """Мягкое извлечение отчёта из битого JSON: статус, переход, артефакт,
    чеклист-обновления по регуляркам. Срабатывает только если строгий
    разбор не удался — битые поля лучше потерянного прогона."""
    if '"status"' not in text:
        return None
    m = _LENIENT_STATUS.search(text)
    if not m:
        return None
    status = m.group(1)

    def field(name: str) -> str | None:
        mm = re.compile(_LENIENT_FIELD_T.format(name)).search(text)
        return _unjson(mm.group(1)) if mm else None

    summary = field("summary_md") or ""
    transition = None
    mt = re.search(
        r'"proposed_transition"\s*:\s*\{[^}]*?"to"\s*:\s*"([a-z_0-9]+)"'
        r'[^}]*?"reason"\s*:\s*"((?:[^"\\]|\\.)*)"',
        text,
    )
    if mt:
        transition = {"to": mt.group(1), "reason": _unjson(mt.group(2))}

    updates = []
    for um in re.finditer(
        r'"checklist_kind"\s*:\s*"(developer|reviewer|tester|psi)"'
        r'[^{}]*?"item_position"\s*:\s*(\d+)'
        r'[^{}]*?"new_status"\s*:\s*"(todo|in_progress|closed|done|failed|not_done)"'
        r'(?:[^{}]*?"text"\s*:\s*"((?:[^"\\]|\\.)*)")?'
        r'(?:[^{}]*?"reason"\s*:\s*"((?:[^"\\]|\\.)*)")?',
        text,
    ):
        updates.append(
            {
                "checklist_kind": um.group(1),
                "item_position": int(um.group(2)),
                "new_status": um.group(3),
                "text": _unjson(um.group(4)) if um.group(4) else None,
                "reason": _unjson(um.group(5)) if um.group(5) else None,
            }
        )

    artifact_md = field("artifact_md")
    artifact_kind = field("artifact_kind")
    if artifact_kind not in ("dev_report", "review_report", "qa_report"):
        artifact_kind = None
        artifact_md = None

    comments = re.findall(r'"comments"\s*:\s*\[(.*?)\]', text, re.S)
    comment_list = []
    if comments:
        for cm in re.finditer(r'"((?:[^"\\]|\\.)*)"', comments[-1]):
            body = _unjson(cm.group(1)).strip()
            if body:
                comment_list.append(body[:4000])

    return RunReport(
        status=status,
        summary_md=summary[:2000] or "(мягкий разбор битого JSON)",
        checklist_updates=updates,
        artifact_md=artifact_md,
        artifact_kind=artifact_kind,
        proposed_transition=transition,
        comments=comment_list[:5],
        raw=text[-4000:],
        dossier_path=_dossier(field("dossier_path")),
        # простая строка — извлекаем и из битого JSON, как dossier_path: потерять
        # причину блокировки значит повторить инцидент AH-377 (карточка без сути)
        blocked_reason=_blocked_reason(field("blocked_reason")),
        # битый JSON: утверждения с доказательствами, неизвестности,
        # tasks_create и handoff_md НЕ извлекаем — тот же принцип, что для
        # claims/unknowns: непроверенное лучше не терять, а выдуманное при
        # регэксп-разборе опасно — частичный список подзадач демон создаст
        # не тем, что просил агент; обрывок документа передачи заменит
        # запасной документ демона из фактов прогона (СТ FNR_17 §4.3.3)
    )


def _dossier(raw) -> str | None:
    """dossier_path из отчёта: непустая строка до 500 знаков."""
    if not isinstance(raw, str):
        return None
    value = raw.strip()
    return value[:500] or None


def _blocked_reason(raw) -> str | None:
    """blocked_reason из отчёта (AH-379): непустая строка ≤500 знаков — короткая
    человеческая причина блокировки «что мешает и что нужно». Едет на карточку
    как есть (гейт blocked, reports.py); обрезка только у перебора лимита, у
    связной причины начало («что мешает») информативнее хвоста."""
    if not isinstance(raw, str):
        return None
    return raw.strip()[:500] or None


def _handoff(raw) -> str | None:
    """handoff_md из отчёта: непустая строка (документ передачи, §4.3.3).
    Текст сохраняется КАК ЕСТЬ (файл документа — точная копия отчёта агента,
    пустая строка и пробелы не режутся). Лимит 20000 применяет сохраняющая
    сторона (handoff.py — обрезка с пометкой под CHECK базы); здесь только
    форма, чтобы битое поле не роняло разбор."""
    if not isinstance(raw, str) or not raw.strip():
        return None
    return raw


# стековые операции (СТ FNR_18 4.2.5 п.5): перечень намеренно узкий,
# расширение — отдельное требование
_STACK_OPS = ("restart_daemon",)


def _stack_op(raw) -> dict | None:
    """stack_op из отчёта: словарь с известной операцией; неизвестная op — None
    (заявитель получает отказ на стороне применения, с записью в хронику)."""
    if not isinstance(raw, dict):
        return None
    op = str(raw.get("op") or "").strip()
    if op not in _STACK_OPS:
        return None
    note = raw.get("note")
    return {"op": op, "note": str(note)[:500] if note else None}


# тот же allowlist, что в API checklist_put: агент не создаёт чеклисты
# произвольного вида, влияющие на чеклист-гейты (анализ 30.10.2026)
_CHECKLIST_KINDS = ("developer", "reviewer", "tester", "psi")


def _comments_list(raw_comments) -> list:
    """comments из отчёта: массив строк; СТРОКА разворачивается в один элемент —
    иначе итерация строки даёт комментарии по одной букве (дефект 31.10:
    «К», «у», «т»… в карточке задачи)."""
    if isinstance(raw_comments, str):
        return [raw_comments]
    return list(raw_comments or [])


def _claims_list(raw_claims) -> list[dict]:
    """claims отчёта: словари с непустым text; evidence — список строк/словарей."""
    out: list[dict] = []
    if isinstance(raw_claims, dict):
        raw_claims = [raw_claims]
    if not isinstance(raw_claims, list):
        return out
    for c in raw_claims[:60]:
        if isinstance(c, str):
            c = {"text": c}
        if not isinstance(c, dict):
            continue
        text = str(c.get("text") or "").strip()
        if not text:
            continue
        evidence = c.get("evidence") or []
        if isinstance(evidence, (str, dict)):
            evidence = [evidence]
        if not isinstance(evidence, list):
            evidence = []
        out.append(
            {
                "text": text[:2000],
                "confidence": str(c.get("confidence") or "inferred").strip().lower(),
                "evidence": evidence[:20],
            }
        )
    return out


# лимит подзадач одного отчёта: декомпозиция истории — единицы-десятки карточек;
# без лимита поток мусора раздувал бы применение отчёта демоном (AH-195)
_TASKS_CREATE_LIMIT = 20
_TITLE_LIMIT = 200
_DESCRIPTION_LIMIT = 8000


def _tasks_create(raw_items) -> list[dict]:
    """tasks_create отчёта: валиден dict с непустым строковым title — остальное
    мусор, фильтруется по образцу checklist-обновлений (_report_from).

    description_md/priority/type_key необязательны; их значения валидирует
    применяющая сторона (reports.py, AH-195) — здесь только форма и обрезка
    строк, чтобы битый элемент не ронял разбор отчёта целиком."""
    out: list[dict] = []
    if not isinstance(raw_items, list):
        return out
    for item in raw_items:
        if len(out) >= _TASKS_CREATE_LIMIT:
            break
        if not isinstance(item, dict):
            continue
        title = item.get("title")
        if not isinstance(title, str) or not title.strip():
            continue
        entry: dict = {"title": title.strip()[:_TITLE_LIMIT]}
        desc = item.get("description_md")
        if isinstance(desc, str) and desc.strip():
            entry["description_md"] = desc[:_DESCRIPTION_LIMIT]
        for key in ("priority", "type_key"):
            val = item.get(key)
            if isinstance(val, str) and val.strip():
                entry[key] = val.strip()
        tags = item.get("tags")
        if isinstance(tags, (list, str)):
            # AH-378: форма сохраняется как есть — нормализацию (строки, дедуп,
            # лимит 8) делает применяющая сторона (helpers.normalize_child_tags),
            # по образцу priority/type_key
            entry["tags"] = tags
        out.append(entry)
    return out


def _report_from(raw: dict, text: str) -> RunReport:
    """Builds RunReport from parsed dict with field type guards."""
    transition = raw.get("proposed_transition")
    if not isinstance(transition, dict) or not isinstance(transition.get("to"), str):
        transition = None
    upd = [
        u
        for u in raw.get("checklist_updates", [])
        if isinstance(u, dict) and u.get("checklist_kind") in _CHECKLIST_KINDS
    ]
    rel = [
        r
        for r in raw.get("relations_updates", [])
        if isinstance(r, dict)
        and isinstance(r.get("task_code"), str)
        and r.get("kind") in ("do_after", "blocked_by")
    ]
    verdict_raw = raw.get("psi_verdict")
    psi_verdict = bool(verdict_raw) if isinstance(verdict_raw, bool) else None
    psi_note_raw = raw.get("psi_note")
    psi_note = (
        str(psi_note_raw)[:4000] if isinstance(psi_note_raw, str) and psi_note_raw.strip() else None
    )

    return RunReport(
        status=raw["status"],
        summary_md=str(raw.get("summary_md", "")),
        checklist_updates=upd,
        relations_updates=rel,
        artifact_md=raw.get("artifact_md"),
        artifact_kind=raw.get("artifact_kind"),
        proposed_transition=transition,
        questions=[q for q in raw.get("questions", []) if isinstance(q, str)],
        comments=[
            c for c in _comments_list(raw.get("comments", [])) if isinstance(c, str) and c.strip()
        ],
        raw=text[-4000:],
        claims=_claims_list(raw.get("claims")),
        unknowns=parse_unknowns(raw.get("unknowns")),
        dossier_path=_dossier(raw.get("dossier_path")),
        tasks_create=_tasks_create(raw.get("tasks_create")),
        handoff_md=_handoff(raw.get("handoff_md")),
        stack_op=_stack_op(raw.get("stack_op")),
        psi_verdict=psi_verdict,
        psi_note=psi_note,
        blocked_reason=_blocked_reason(raw.get("blocked_reason")),
        choices=_choices(raw.get("choices")),
        recommended=_recommended(raw.get("recommended")),
    )


def _choices(raw) -> list[str]:
    if isinstance(raw, str):
        raw = raw.split("\n")
    if not isinstance(raw, list):
        return []
    return [str(c).strip()[:300] for c in raw if str(c).strip()][:6]


def _recommended(raw) -> str | None:
    if raw is None or isinstance(raw, bool):
        return None
    text = str(raw).strip()
    return text[:300] or None


def _tail(s: str, n: int = 600) -> str:
    s = (s or "").strip()
    return s if len(s) <= n else f"…{s[-n:]}"
