"""«Решение владельца» — только со ссылкой на проверяемый источник (СТ FNR-22 4.1.4).

Инцидент AH-387: шаг одной сессии «шрифты не подключать» (капсула v11) через
десять сессий стал «решением владельца v11» и попал в комментарий кода.
Правило: формулировка о решении владельца в капсуле передачи, отчёте этапа и
комментариях агента принимается, только если рядом (в той же строке) стоит
ссылка на источник и источник существует:

- ``постановка vN [§…]`` / ``постановка AH-12 vN`` — версия постановки задачи
  или её истории (1 ≤ N ≤ текущей версии эталона);
- ``comment:<id>`` — комментарий человека (id или первые 8 знаков);
- ``question:<id>`` — ответ человека на вопрос агента;
- ``канон:<навык>`` — правило из методологии (навык есть в реестре).

Строка, дословно цитирующая постановку задачи или её истории, источником
считается сама постановка. Автовыбор на развилке — «автовыбор агента,
вопрос <id>», не решение владельца.
"""

from __future__ import annotations

import re
import uuid

import sqlalchemy as sa

# маркеры: «решение владельца» во всех падежах, «владелец решил/сказал/…»
# (до двух слов между), «по указанию владельца», «решено владельцем», англ.
_MARKER = re.compile(
    r"решени[еяюий]\w*\s+владельц"
    r"|владел(?:ец|ьца|ьцу|ьцем|ьце)\s+(?:\S+\s+){0,2}?"
    r"(?:решил|сказал|разрешил|запретил|велел|указал|утвердил|одобрил|согласовал|"
    r"попросил|просил|выбрал|потребовал)"
    r"|указани[еяюий]\w*\s+владельц"
    r"|(?:решено|разрешено|запрещено|утверждено|одобрено|согласовано|велено)\s+владельц"
    r"|owner(?:'s)?\s+decision|owner\s+(?:decided|said|approved|allowed|forbade|requested)"
    r"|decided\s+by\s+(?:the\s+)?owner",
    re.IGNORECASE,
)
_NEGATION = re.compile(r"(?:\bне|\bnot|\bnot an?)\s*$", re.IGNORECASE)

_REF_SPEC = re.compile(
    r"постановк\w*\s+(?:(?P<code>[A-Za-zА-Яа-я][A-Za-zА-Яа-я0-9_]*-\d+)\s+)?v(?P<ver>\d+)",
    re.IGNORECASE,
)
_REF_ID = re.compile(r"\b(?P<kind>comment|question):(?P<id>[0-9a-fA-F][0-9a-fA-F-]{7,35})")
_REF_CANON = re.compile(r"канон:\s*(?P<name>[^\s,;:)»\"']+)", re.IGNORECASE)

FORMAT_HINT = (
    "Источник ставь в той же строке: «постановка vN §…» (или «постановка AH-… vN»), "
    "«comment:<id>» (комментарий человека), «question:<id>» (ответ человека), "
    "«канон:<навык>». Нет источника — пиши «решение сессии: … (обоснование)»; "
    "выбор на развилке без ответа — «автовыбор агента, вопрос <id>»."
)


def _refs(segment: str) -> list[tuple[str, str, str | None]]:
    """Ссылки строки: (вид, значение, код задачи для постановки)."""
    refs: list[tuple[str, str, str | None]] = []
    for m in _REF_SPEC.finditer(segment):
        refs.append(("spec", m.group("ver"), m.group("code")))
    for m in _REF_ID.finditer(segment):
        refs.append((m.group("kind").lower(), m.group("id").lower(), None))
    for m in _REF_CANON.finditer(segment):
        refs.append(("canon", m.group("name"), None))
    return refs


def has_ref(line: str) -> bool:
    return bool(_refs(line))


def find_claims(text: str) -> list[tuple[str, list[tuple[str, str, str | None]]]]:
    """Строки с формулировкой о решении владельца и ссылки в них.
    Заголовки markdown пропускаются (заголовок раздела — не утверждение),
    отрицание («а не решение владельца») — тоже."""
    found = []
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        hit = False
        for m in _MARKER.finditer(line):
            if _NEGATION.search(line[: m.start()][-12:]):
                continue
            hit = True
            break
        if hit:
            found.append((line, _refs(line)))
    return found


def _snip(line: str, n: int = 80) -> str:
    return line if len(line) <= n else line[: n - 1] + "…"


def _norm(text: str) -> str:
    return re.sub(r"[\s*_`>«»\"'—–-]+", " ", text or "").strip().lower()


async def _family(session, task) -> tuple[set[uuid.UUID], dict[str, object]]:
    """Задача, её история и дети истории (или дети самой истории)."""
    from repository.models import Task

    story_id = task.story_id or task.id
    rows = (
        (
            await session.execute(
                sa.select(Task).where(sa.or_(Task.id == story_id, Task.story_id == story_id))
            )
        )
        .scalars()
        .all()
    )
    tasks = {t.code.upper(): t for t in rows}
    tasks.setdefault(task.code.upper(), task)
    return {t.id for t in tasks.values()}, tasks


async def _human(session, user_id) -> bool:
    from repository.models import User

    if user_id is None:
        return False
    u = await session.get(User, user_id)
    return bool(u and u.user_type == "human" and not u.is_chat_bot and not u.is_service)


async def _check_ref(session, task, family, by_code, ref) -> str | None:
    """None — источник подтверждён; иначе причина отказа."""
    from repository.models import TaskComment, TaskQuestion, ToolArtifact

    kind, value, code = ref
    if kind == "spec":
        target = by_code.get(code.upper()) if code else task
        if target is None:
            return f"«постановка {code}»: задача вне этой истории"
        ver = int(value)
        if ver < 1 or ver > int(target.ref_version or 1):
            return f"«постановка v{ver}»: у {target.code} версии v1…v{target.ref_version}"
        return None
    if kind in ("comment", "question"):
        model = TaskComment if kind == "comment" else TaskQuestion
        row = (
            await session.execute(
                sa.select(model)
                .where(
                    sa.cast(model.id, sa.String).like(value + "%"),
                    model.task_id.in_(list(family)),
                )
                .limit(2)
            )
        ).scalars()
        rows = list(row)
        if not rows:
            return f"«{kind}:{value}» не найден в этой задаче и её истории"
        if len(rows) > 1:
            return f"«{kind}:{value}» неоднозначен — дай больше знаков id"
        obj = rows[0]
        if kind == "comment":
            if not await _human(session, obj.author_id):
                return f"«comment:{value}» написал не человек"
            return None
        if not (obj.answer or "").strip() or not await _human(session, obj.answered_by):
            return (
                f"на «question:{value}» человек не ответил — это автовыбор агента, "
                "а не решение владельца"
            )
        return None
    if kind == "canon":
        exists = (
            await session.execute(
                sa.select(ToolArtifact.id).where(
                    ToolArtifact.kind == "skill", ToolArtifact.name == value
                )
            )
        ).first()
        return None if exists else f"«канон:{value}» — такого навыка нет в реестре"
    return "неизвестный вид источника"


async def check_owner_sources(
    session, task, texts: dict[str, str], owner_lines: list[str] | None = None
) -> list[str]:
    """Нарушения правила источника по набору текстов (подпись → текст).
    owner_lines — строки раздела «Решения владельца» капсулы: каждая обязана
    иметь подтверждённый источник, даже без слова-маркера."""
    claims: list[tuple[str, str, list]] = []
    for label, text in texts.items():
        for line, refs in find_claims(text):
            claims.append((label, line, refs))
    for line in owner_lines or []:
        claims.append(("решения владельца", line, _refs(line)))
    if not claims:
        return []
    family, by_code = await _family(session, task)
    specs = [_norm(t.description_md) for t in by_code.values() if t.description_md]
    errors: list[str] = []
    for label, line, refs in claims:
        norm = _norm(line)
        if len(norm) >= 15 and any(norm in s for s in specs):
            continue  # дословная цитата постановки — источник сама постановка
        if not refs:
            errors.append(f"{label}: «{_snip(line)}» — без источника")
            continue
        reasons = [await _check_ref(session, task, family, by_code, r) for r in refs]
        if any(r is None for r in reasons):
            continue
        errors.append(f"{label}: «{_snip(line)}» — {reasons[0]}")
    return list(dict.fromkeys(errors))


def unsourced(texts: dict[str, str]) -> list[str]:
    """Без БД: строки с маркером и без единой ссылки (проверка формы)."""
    out = []
    for label, text in texts.items():
        for line, refs in find_claims(text):
            if not refs:
                out.append(f"{label}: «{_snip(line)}» — без источника")
    return out


def format_error(errors: list[str]) -> str:
    more = f" (и ещё {len(errors) - 1})" if len(errors) > 1 else ""
    return f"«решение владельца» без проверяемого источника: {errors[0]}{more}. {FORMAT_HINT}"


def _report_texts(payload: dict) -> dict[str, str]:
    texts: dict[str, str] = {}
    for key in ("summary_md", "blocked_reason", "artifact_md", "handoff_md"):
        val = payload.get(key)
        if isinstance(val, str) and val.strip():
            texts[key] = val
    raw = payload.get("comments")
    comments = [raw] if isinstance(raw, str) else list(raw or [])
    for i, c in enumerate(comments, 1):
        text = c.get("text") if isinstance(c, dict) else c
        if isinstance(text, str) and text.strip():
            texts[f"comments[{i}]"] = text
    for i, c in enumerate(payload.get("claims") or [], 1):
        text = c.get("text") if isinstance(c, dict) else c
        if isinstance(text, str) and text.strip():
            texts[f"claims[{i}]"] = text
    pt = payload.get("proposed_transition")
    if isinstance(pt, dict) and isinstance(pt.get("reason"), str):
        texts["proposed_transition.reason"] = pt["reason"]
    return texts


async def fallback_report_error(session, task, report) -> str | None:
    """Отчёт резервного JSON-канала (мимо submit_report, где правило проверено
    в сессии): то же правило источника при применении — иначе предохранитель
    сдачи («повторный отказ → резервный канал») был бы обходом."""
    if getattr(report, "via_tool", False):
        return None
    payload = {
        "summary_md": report.summary_md,
        "blocked_reason": report.blocked_reason,
        "artifact_md": report.artifact_md,
        "handoff_md": report.handoff_md,
        "comments": report.comments,
        "claims": report.claims,
        "proposed_transition": report.proposed_transition,
    }
    errors = await check_owner_sources(session, task, _report_texts(payload))
    return format_error(errors) if errors else None


async def report_owner_error(maker, task_id, payload: dict) -> str | None:
    """Ошибка для submit_report или None. Без maker — только проверка формы."""
    texts = _report_texts(payload)
    if maker is None:
        errors = unsourced(texts)
        return format_error(errors) if errors else None
    from repository.models import Task

    async with maker() as s:
        task = await s.get(Task, task_id)
        if task is None:
            return None
        errors = await check_owner_sources(s, task, texts)
    return format_error(errors) if errors else None
