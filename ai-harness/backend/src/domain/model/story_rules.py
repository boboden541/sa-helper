"""Правила истории и план детей (СТ FNR-22 4.2.2, 4.2.3, 4.6.2) — чистые функции.

Правила истории — разделы постановки с заголовками из настраиваемого списка;
они входят в контекст каждого ребёнка дословно (AH-384: правила переноса
получила 1 из 6 интерфейсных задач — пересказ планировщика их потерял).
Критерии приёмки истории закрепляются за детьми ссылкой «AC истории N» или
помечаются «уровень истории». Слова порядка в постановках без связей —
признак того, что порядок остался словами плана.
"""

from __future__ import annotations

import fnmatch
import json
import re

DEFAULT_RULES_HEADINGS = (
    "Правила истории",
    "Решения владельца",
    "Как переносить",
    "Критерии приёмки",
    "Разрешённые отклонения",
)
RULES_MAX_CHARS = 8000
CRITERIA_HEADINGS = ("критерии приёмки", "критерии приемки")
STORY_LEVEL_MARK = "уровень истории"

_MD_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
_BOLD_HEADING = re.compile(r"^\*\*(.+?)\*\*:?\s*$")
_CRITERION_ITEM = re.compile(r"^\s{0,3}(?:[-*]\s+)?(?:\*\*)?(?:AC[\s-]?)?(\d{1,3})[.):]\s+\S")
_AC_REF = re.compile(r"AC\s+истории\s+(\d{1,3}(?:\s*(?:,|и|-|–|—)\s*\d{1,3})*)", re.IGNORECASE)

# порядок выполнения, высказанный словами (СТ 4.2.3 п.3): «основа первой»,
# «после задачи…», «зависит от», «от неё зависят»; «после нажатия» — не порядок
ORDER_PATTERNS = (
    re.compile(r"\bзависит\s+от\b", re.IGNORECASE),
    re.compile(r"\bот\s+(?:неё|нее|этой\s+задачи|него)\s+зависят\b", re.IGNORECASE),
    re.compile(
        r"\b(?:основа|задача|делается|идёт|идет|стартует|выполняется|вливается|влить)\s+"
        r"(?:перв(?:ой|ым)|последн(?:ей|им))\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bпосле\s+(?:задач[иы]?|основы|влития|вливания|сдачи|подзадач[иы]?|[A-Z]{1,10}-\d+)\b",
        re.IGNORECASE,
    ),
    re.compile(r"\bне\s+раньше\s+(?:задач[иы]?|основы|[A-Z]{1,10}-\d+)\b", re.IGNORECASE),
)

SCOPE_MAX_ITEMS = 50
SCOPE_MAX_LEN = 200


def parse_list_setting(value: str | None, default: tuple[str, ...] = ()) -> tuple[str, ...]:
    """Список из настройки: JSON-массив или строки через запятую/перевод строки."""
    if value is None or not value.strip():
        return default
    text = value.strip()
    try:
        data = json.loads(text)
    except ValueError:
        data = [part for chunk in text.splitlines() for part in chunk.split(",")]
    if isinstance(data, str):
        data = [data]
    if not isinstance(data, list):
        return default
    out = tuple(str(x).strip() for x in data if str(x).strip())
    return out or default


def _heading(line: str) -> tuple[int, str] | None:
    m = _MD_HEADING.match(line.strip())
    if m:
        return len(m.group(1)), m.group(2).strip()
    m = _BOLD_HEADING.match(line.strip())
    if m:
        return 7, m.group(1).strip().rstrip(":")  # жирная строка — ниже любого «#»
    return None


def _norm(title: str) -> str:
    t = re.sub(r"^[\d.\s]+", "", title.strip().lower()).replace("ё", "е")
    return re.sub(r"[*_`:]+", "", t).strip()


def extract_sections(md: str, headings: tuple[str, ...]) -> list[tuple[str, str]]:
    """Разделы с заголовками из списка — дословно (заголовок + тело до заголовка
    того же или более высокого уровня). Совпадение заголовка — начало строки
    без учёта регистра, «ё», нумерации и разметки."""
    wanted = [_norm(h) for h in headings if h.strip()]
    lines = (md or "").splitlines()
    out: list[tuple[str, str]] = []
    i = 0
    while i < len(lines):
        head = _heading(lines[i])
        if head and any(_norm(head[1]).startswith(w) for w in wanted):
            level = head[0]
            j = i + 1
            while j < len(lines):
                nxt = _heading(lines[j])
                if nxt and nxt[0] <= level:
                    break
                j += 1
            body = "\n".join(lines[i:j]).rstrip()
            out.append((head[1], body))
            i = j
            continue
        i += 1
    return out


def rules_text(md: str, headings: tuple[str, ...]) -> str:
    return "\n\n".join(body for _t, body in extract_sections(md, headings)).strip()


def story_criteria(md: str) -> list[int]:
    """Номера пунктов раздела «Критерии приёмки» истории (верхний уровень списка)."""
    nums: list[int] = []
    for _title, body in extract_sections(md, CRITERIA_HEADINGS):
        for line in body.splitlines()[1:]:
            m = _CRITERION_ITEM.match(line)
            if m and int(m.group(1)) not in nums:
                nums.append(int(m.group(1)))
    return nums


def story_level_in_story(md: str) -> set[int]:
    """Критерии, помеченные «уровень истории» прямо в постановке истории."""
    marked: set[int] = set()
    for _title, body in extract_sections(md, CRITERIA_HEADINGS):
        for line in body.splitlines()[1:]:
            m = _CRITERION_ITEM.match(line)
            if m and STORY_LEVEL_MARK in line.lower():
                marked.add(int(m.group(1)))
    return marked


def _expand(spec: str) -> set[int]:
    out: set[int] = set()
    parts = re.split(r"\s*(?:,|и)\s*", spec)
    for part in parts:
        rng = re.split(r"\s*[-–—]\s*", part.strip())
        if len(rng) == 2 and rng[0].isdigit() and rng[1].isdigit():
            a, b = int(rng[0]), int(rng[1])
            if 0 < a <= b and b - a <= 50:
                out.update(range(a, b + 1))
        elif part.strip().isdigit():
            out.add(int(part.strip()))
    return out


def criteria_refs(text: str) -> set[int]:
    """Номера из ссылок «AC истории N» (списки «1, 2 и 4», диапазоны «1–3»)."""
    found: set[int] = set()
    for m in _AC_REF.finditer(text or ""):
        found |= _expand(m.group(1))
    return found


def story_level_refs(text: str) -> set[int]:
    """В плане: строки со ссылкой «AC истории N» и пометкой «уровень истории»."""
    marked: set[int] = set()
    for line in (text or "").splitlines():
        if STORY_LEVEL_MARK in line.lower():
            marked |= criteria_refs(line)
    return marked


def order_phrases(text: str) -> list[str]:
    hits: list[str] = []
    for pat in ORDER_PATTERNS:
        for m in pat.finditer(text or ""):
            phrase = m.group(0).strip()
            if phrase.lower() not in {h.lower() for h in hits}:
                hits.append(phrase)
    return hits


def normalize_scope(raw) -> tuple[list[str], list[str]]:
    """Охват файлов задачи: (шаблоны, проблемы). Пути — относительно корня
    репозитория, без «..» и абсолютных путей; дубли схлопываются."""
    if raw is None:
        return [], []
    if isinstance(raw, str):
        raw = [p for chunk in raw.splitlines() for p in chunk.split(",")]
    if not isinstance(raw, list):
        return [], ["file_scope — список шаблонов путей"]
    out: list[str] = []
    problems: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            problems.append(f"file_scope: не строка {str(item)[:40]}")
            continue
        p = item.strip().replace("\\", "/")
        while p.startswith("./"):
            p = p[2:]
        if not p:
            continue
        if p.startswith("/") or ".." in p.split("/"):
            problems.append(f"file_scope: «{p[:80]}» — нужен путь от корня репозитория")
            continue
        if len(p) > SCOPE_MAX_LEN:
            problems.append(f"file_scope: шаблон длиннее {SCOPE_MAX_LEN} символов")
            continue
        if p not in out:
            out.append(p)
    if len(out) > SCOPE_MAX_ITEMS:
        problems.append(f"file_scope: больше {SCOPE_MAX_ITEMS} шаблонов — укрупни")
        out = out[:SCOPE_MAX_ITEMS]
    return out, problems


def path_matches(path: str, patterns) -> bool:
    """Путь подходит под шаблон: fnmatch («*» и «**» захватывают «/»), шаблон-
    каталог «dir/» и точный путь."""
    p = (path or "").strip().lstrip("./")
    for g in patterns or ():
        g = str(g).strip()
        if not g:
            continue
        if g.endswith("/"):
            if p.startswith(g):
                return True
            continue
        if p == g or fnmatch.fnmatchcase(p, g.replace("**/", "*").replace("**", "*")):
            return True
        if fnmatch.fnmatchcase(p, g):
            return True
    return False
