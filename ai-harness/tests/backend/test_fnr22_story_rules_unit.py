"""FNR-22 4.2.2/4.2.3/4.6.2: разбор правил истории, критериев, слов порядка, охвата."""

from __future__ import annotations

from domain.model.story_rules import (
    DEFAULT_RULES_HEADINGS,
    criteria_refs,
    extract_sections,
    normalize_scope,
    order_phrases,
    parse_list_setting,
    path_matches,
    rules_text,
    story_criteria,
    story_level_in_story,
    story_level_refs,
)

STORY = """# Редизайн

## Контекст
Не правило — в блок не входит.

## Как переносить
CSS прототипа переносится как есть.
### Разметка
Классы прототипа в разметке компонентов.

## Критерии приёмки
1. Шапка из четырёх элементов.
2) Пилюля паузы янтарная.
- 3. Общая сверка с прототипом (уровень истории).

**Разрешённые отклонения:**
Шрифт — системный.

## Границы
Не входит.
"""


def test_sections_verbatim_with_subsections():
    sections = extract_sections(STORY, DEFAULT_RULES_HEADINGS)
    titles = [t for t, _ in sections]
    # жирная строка внутри раздела «##» — его подраздел: текст входит дословно
    assert titles == ["Как переносить", "Критерии приёмки"]
    move = sections[0][1]
    assert move.startswith("## Как переносить")
    assert "### Разметка\nКлассы прототипа в разметке компонентов." in move
    text = rules_text(STORY, DEFAULT_RULES_HEADINGS)
    assert "Не правило" not in text and "Не входит" not in text
    assert "Шрифт — системный." in text


def test_bold_headings_as_sections():
    md = "**Правила истории**\nНе трогать API.\n\n**Границы**\nНе входит.\n"
    assert rules_text(md, DEFAULT_RULES_HEADINGS) == "**Правила истории**\nНе трогать API."


def test_criteria_and_story_level():
    assert story_criteria(STORY) == [1, 2, 3]
    assert story_level_in_story(STORY) == {3}
    assert story_criteria("## Как переносить\n1. не критерий") == []


def test_criteria_refs_lists_and_ranges():
    assert criteria_refs("Закрывает AC истории 2") == {2}
    assert criteria_refs("AC истории 1, 3 и 5") == {1, 3, 5}
    assert criteria_refs("AC истории 2–4") == {2, 3, 4}
    assert story_level_refs("- AC истории 6 — уровень истории\n- AC истории 7") == {6}


def test_order_phrases():
    assert order_phrases("Основа первой, остальные потом")
    assert order_phrases("Делается после задачи «Основа»")
    assert order_phrases("Зависит от AH-5")
    assert order_phrases("Стартует после AH-12")
    assert not order_phrases("После нажатия кнопки появляется плашка")
    assert not order_phrases("Пункт первый из списка")


def test_scope_normalize_and_match():
    scope, problems = normalize_scope(["./frontend/src/**", "frontend/src/**", "", "a.css"])
    assert scope == ["frontend/src/**", "a.css"] and problems == []
    _, bad = normalize_scope(["/etc/passwd", "../x"])
    assert len(bad) == 2
    assert normalize_scope("a, b\nc")[0] == ["a", "b", "c"]
    assert path_matches("frontend/src/board/Card.tsx", ["frontend/src/**"])
    assert path_matches("frontend/src/styles.css", ["frontend/src/styles.css"])
    assert path_matches("docs/x.md", ["docs/"])
    assert not path_matches("backend/app.py", ["frontend/**"])
    assert parse_list_setting('["a", "b"]') == ("a", "b")
    assert parse_list_setting("", ("x",)) == ("x",)
