"""Обращение агента к человеку: причина блокировки и вопрос с вариантами.

Читатель — системный аналитик, а не разработчик: человеческая часть написана
языком задачи и верхнеуровневой техники («тест поведения», «сверка экранов с
прототипом»), без файлов, строк, хешей и кодов проверок — им место в разделе
«Технические детали». Раздел «Корень» заставляет различить: мешает задача или
правило/инструмент — во втором случае среди вариантов должна быть его правка.
"""

from __future__ import annotations

import re

SITUATION = "Что случилось"
WHY_BLOCKED = "Почему задача не может продолжить сама"
WHY_ASKED = "Почему нужен ваш ответ"
ROOT = "Корень"
NEED = "Что нужно от вас"
OPTIONS = "Варианты"
ADVICE = "Рекомендую"
DETAILS = "Технические детали"

BLOCK_SECTIONS = (SITUATION, WHY_BLOCKED, ROOT, NEED)
QUESTION_SECTIONS = (SITUATION, WHY_ASKED, ROOT, OPTIONS, ADVICE)

REASON_MAX = 300
HUMAN_MAX = 1800
CHOICE_MAX = 120

BLOCK_TEMPLATE = (
    f"**{SITUATION}.** 1–3 предложения: что произошло — языком задачи.\n"
    f"**{WHY_BLOCKED}.** Какое правило или препятствие не даёт продолжить.\n"
    f"**{ROOT}.** В задаче или в правиле/инструменте (каком) — и почему.\n"
    f"**{NEED}.** Какое решение или действие человека нужно.\n"
    f"**{OPTIONS}.**\n1. <вариант 1> — <к чему приведёт>\n2. <вариант 2> — <к чему приведёт>\n"
    f"**{ADVICE}.** Номер варианта и почему.\n"
    f"**{DETAILS}.** Файлы, коды проверок, коммиты — по желанию."
)
QUESTION_TEMPLATE = (
    f"**{SITUATION}.** 1–3 предложения: что произошло — языком задачи.\n"
    f"**{WHY_ASKED}.** Почему решить без человека нельзя.\n"
    f"**{ROOT}.** В задаче или в правиле/инструменте (каком). Если мешает правило или "
    "инструмент — среди вариантов должна быть его правка (решает человек).\n"
    f"**{OPTIONS}.**\n1. <вариант 1> — <к чему приведёт>\n2. <вариант 2> — <к чему приведёт>\n"
    f"**{ADVICE}.** Номер варианта и почему.\n"
    f"**{DETAILS}.** Файлы, коды проверок, коммиты — по желанию."
)

_LABELS = (
    (SITUATION, r"что\s+случилось"),
    (WHY_BLOCKED, r"почему\s+задача\s+не\s+может\s+продолжить\s+сама"),
    (WHY_ASKED, r"почему\s+нуж[её]н\s+ваш\s+ответ"),
    (ROOT, r"корень(?:\s+проблемы)?"),
    (NEED, r"что\s+нужно\s+от\s+вас"),
    (OPTIONS, r"варианты"),
    (ADVICE, r"рекомендую|рекомендация"),
    (DETAILS, r"технические\s+детали"),
)
_LABEL_ALT = "|".join(f"(?:{pat})" for _n, pat in _LABELS)
# заголовок — в начале строки или жирный посреди абзаца («… **Корень.** …»)
_HEAD = re.compile(
    r"(?:(?:^|\n)[ \t#>*_-]*|\*\*\s*|__\s*)(?P<label>" + _LABEL_ALT + r")\s*[.:]?\s*"
    r"(?:\*\*|__)?\s*[.:—-]?",
    re.IGNORECASE,
)
_LABEL_RX = [(name, re.compile(pat, re.IGNORECASE)) for name, pat in _LABELS]

_JARGON = (
    (
        "файл или строка кода",
        r"\b[\w./-]*[\w-]\.(?:py|tsx?|jsx?|mjs|cjs|json|md|css|sql|ya?ml|sh|toml|html)(?::\d+)?\b",
    ),
    ("хеш коммита", r"\b(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{7,40}\b"),
    ("регулярное выражение", r"(?<![\w/])/[^/\s]{1,40}/[gimsuy]{1,3}\b"),
    ("служебный идентификатор", r"\b[a-z][a-z0-9]*(?:_[a-z0-9]+)+\b"),
    ("код проверки", r"\b[a-z][a-z0-9]*(?:-[a-z0-9]+){2,}\b|\b[a-z]+-[a-z]*\d[a-z0-9]*\b"),
    ("внутренний код", r"\b[A-Z]-[0-9a-f]{6,}\b|\bcheck:[0-9a-f]{6,}\b"),
    ("вызов функции", r"\b[A-Za-z_][A-Za-z0-9_]*\(\)"),
    ("CSS-селектор", r"(?:(?<=\s)|^)\.[a-z][a-z0-9-]+"),
)
_JARGON_RE = [(name, re.compile(pat)) for name, pat in _JARGON]
_TASK_CODE = re.compile(r"\b[A-Z][A-Z0-9]{0,15}-\d+\b")


def plural_ru(n: int, one: str, few: str, many: str) -> str:
    """«1 прогон», «2 прогона», «5 прогонов»."""
    n = abs(int(n))
    if n % 10 == 1 and n % 100 != 11:
        word = one
    elif 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        word = few
    else:
        word = many
    return f"{n} {word}"


def sections(text: str) -> dict[str, str]:
    """Разделы обращения по заголовкам; текст до первого заголовка — под ключом ""."""
    out: dict[str, str] = {}
    text = text or ""
    matches = list(_HEAD.finditer(text))
    out[""] = text[: matches[0].start()].strip() if matches else text.strip()
    for i, m in enumerate(matches):
        label = m.group("label")
        name = next(n for n, rx in _LABEL_RX if rx.fullmatch(label))
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        out[name] = (out.get(name, "") + " " + text[m.end() : end].strip(" *_\n\t")).strip()
    return out


def human_text(text: str) -> str:
    """Всё, кроме «Технических деталей», — то, что читает человек."""
    parts = sections(text)
    return "\n".join(v for k, v in parts.items() if k != DETAILS and v)


def jargon(text: str, limit: int = 6) -> list[str]:
    """Примеры технического жаргона в человеческой части: «вид: фрагмент»."""
    found: list[str] = []
    for name, rx in _JARGON_RE:
        for m in rx.finditer(text or ""):
            sample = f"{name}: {m.group(0).strip()}"
            if sample not in found:
                found.append(sample)
            if len(found) >= limit:
                return found
    return found


def mentioned_tasks(text: str) -> set[str]:
    return set(_TASK_CODE.findall(text or ""))


def _jargon_problem(text: str, where: str) -> list[str]:
    bad = jargon(text)
    if not bad:
        return []
    return [
        f"в {where} технический жаргон ({'; '.join(bad)}) — перескажи языком задачи, "
        f"а файлы и коды перенеси в «{DETAILS}»"
    ]


def appeal_problems(text: str, required: tuple[str, ...]) -> list[str]:
    """Чего не хватает обращению: разделов, человеческого языка, краткости."""
    parts = sections(text)
    problems = []
    missing = [name for name in required if not parts.get(name)]
    if missing:
        problems.append("нет разделов: " + ", ".join(f"«{m}»" for m in missing))
    human = human_text(text)
    if len(human) > HUMAN_MAX:
        problems.append(f"человеческая часть длиннее {HUMAN_MAX} знаков — сократи")
    return problems + _jargon_problem(human, "человеческой части")


def reason_problems(reason: str) -> list[str]:
    """Короткая причина блокировки — её видно на доске и в шапке карточки."""
    text = (reason or "").strip()
    problems = []
    if len(text) > REASON_MAX:
        problems.append(
            f"blocked_reason длиннее {REASON_MAX} знаков — оставь одну-две фразы: что "
            "случилось и что нужно от человека; подробности — в комментарии-обращении"
        )
    return problems + _jargon_problem(text, "blocked_reason")


def choices_problems(choices: list[str], recommended: str | None) -> list[str]:
    problems = []
    long = [c for c in choices if len(c) > CHOICE_MAX]
    if long:
        problems.append(
            f"варианты длиннее {CHOICE_MAX} знаков ({len(long)}) — подпись кнопки короткая, "
            f"последствия варианта опиши в разделе «{OPTIONS}» текста вопроса"
        )
    if len(choices) == 1:
        problems.append("один вариант — это не выбор: дай минимум два")
    if choices and recommended and not _recommended_ok(choices, recommended):
        problems.append("recommended должен совпадать с одним из вариантов (текстом или номером)")
    bad = jargon(" ".join(choices))
    if bad:
        problems.append(f"в вариантах технический жаргон ({'; '.join(bad)})")
    return problems


def _recommended_ok(choices: list[str], recommended: str) -> bool:
    rec = recommended.strip().rstrip(".")
    if rec.isdigit():
        return 1 <= int(rec) <= len(choices)
    return any(rec == c.strip() or c.strip().startswith(rec) for c in choices)
