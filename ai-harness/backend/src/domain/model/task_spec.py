"""Проверка полноты постановки ребёнка истории (решение владельца 25.12.2026).

Владелец: «задача должна быть самостоятельной и достаточной для разработки —
простое описание и системные абстракции, как в /fnr-system-requirements».
Планировщик AH-384 писал детям перечень функций со ссылками «см. concept.md
§6» — разработчики 430 раз лезли в материалы сами. Проверка: обязательные
разделы шаблона (decomposer-methodology, «Шаблон постановки ребёнка»), нет
отсылок вместо содержания, размер в бюджете одной-двух сессий."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

# раздел → варианты заголовка (регистр не важен, «##»/«**» не важны)
REQUIRED_SECTIONS: dict[str, tuple[str, ...]] = {
    "Как сейчас / как будет": ("как сейчас", "как будет", "общее описание"),
    "Что сделать (правила)": ("что сделать", "описание доработок", "нужно реализовать"),
    "Контракты и данные": ("контракт", "данные и api", "api и данные", "интерфейсы"),
    "Затрагиваемые компоненты (файл:строка)": ("затрагиваемые компоненты", "якоря"),
    "Критерии приёмки": ("критерии приёмки", "критерии приемки"),
    "Границы (что не входит)": ("не входит", "границы"),
}
_UI_SECTION = ("Эталон интерфейса (разметка/классы/состояния)", ("эталон", "разметка", "вёрстка"))

# отсылка вместо содержания: «см. concept.md §6», «по прототипу card.js» без выдержки
_REFERENCE_ONLY = re.compile(
    r"\b(см\.|смотри|по образцу|согласно)\s+[`«\"]?[\w./-]+\.(md|js|css|html|ts|tsx)\b",
    re.IGNORECASE,
)

MIN_CHARS = 1500
MAX_CHARS = 20_000


@dataclass
class SpecCheck:
    ok: bool
    missing: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)

    def message(self) -> str:
        parts = []
        if self.missing:
            parts.append("нет разделов: " + "; ".join(self.missing))
        parts.extend(self.problems)
        return (
            "постановка неполна — " + " | ".join(parts) + ". Шаблон — "
            "decomposer-methodology «Шаблон постановки ребёнка»: задача должна быть "
            "самостоятельной, без отсылок к материалам вместо содержания"
        )


def _headings(text: str) -> str:
    lines = []
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("#") or s.startswith("**") or s.endswith(":"):
            lines.append(s.lower())
    return "\n".join(lines)


def check_task_spec(description: str, tags: list[str] | None = None) -> SpecCheck:
    text = (description or "").strip()
    heads = _headings(text)
    missing = [
        name
        for name, variants in REQUIRED_SECTIONS.items()
        if not any(v in heads for v in variants)
    ]
    if "ui" in {t.lower() for t in (tags or [])} and not any(v in heads for v in _UI_SECTION[1]):
        missing.append(_UI_SECTION[0])
    problems: list[str] = []
    if len(text) < MIN_CHARS:
        problems.append(f"слишком коротко ({len(text)} симв., нужно от {MIN_CHARS})")
    if len(text) > MAX_CHARS:
        problems.append(
            f"слишком длинно ({len(text)} симв., бюджет {MAX_CHARS}) — раздели задачу на две"
        )
    refs = _REFERENCE_ONLY.findall(text)
    if len(refs) >= 3:
        problems.append(f"{len(refs)} отсылок «см. файл» — перенеси нужные выдержки в постановку")
    return SpecCheck(ok=not missing and not problems, missing=missing, problems=problems)
