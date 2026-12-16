"""Фикс AH-278 (16.12): названия подзадач длиннее 64 символов обрезаются
демоном с «…», полный текст переезжает в начало описания — замечания
ревизии ПСИ больше не теряются молча (лимит валидации названия задачи)."""

from __future__ import annotations

from daemon.scheduler.helpers import fit_child_title


def test_short_title_untouched():
    assert fit_child_title("Короткое название", "описание") == ("Короткое название", "описание")


def test_long_title_truncated_to_limit():
    long = "[ПСИ] Дельта-регистрация оставляет пустые группы-фантомы в psi.md и psi-чеклисте"
    title, desc = fit_child_title(long, "чинить фантомы")
    assert len(title) == 64
    assert title.endswith("…")
    assert desc.startswith(f"Полное название: {long}")
    assert "чинить фантомы" in desc


def test_long_title_without_description():
    title, desc = fit_child_title("x" * 80)
    assert len(title) == 64
    assert desc == f"Полное название: {'x' * 80}"


def test_long_title_exactly_at_limit():
    title, desc = fit_child_title("y" * 64, "")
    assert title == "y" * 64
    assert desc == ""
