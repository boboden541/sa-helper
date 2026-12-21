"""AH-378: лимит тегов валидации параметризован (max_total).

ФТ-ah-6 (максимум 5 на задаче, включая авторский) не тронут — дефолт
max_total=5 сохраняет поведение API/PATCH/Eve; путь декомпозиции передаёт
9 = 8 меток Планировщика + авторский by_ai.
"""

from __future__ import annotations

import pytest
from domain.model.validators import DomainError, validate_tags


def test_default_limit_5_unchanged():
    """Дефолт не изменился: 5 всего проходит, 6 — DomainError (ФТ-ah-6)."""
    assert validate_tags("by_ai", ["a", "b", "c", "d"]) == ["by_ai", "a", "b", "c", "d"]
    with pytest.raises(DomainError):
        validate_tags("by_ai", ["a", "b", "c", "d", "e"])


def test_max_total_parameter_for_decomposition():
    """Декомпозиция: max_total=9 пропускает 8 меток Планировщика + by_ai,
    девятая метка — DomainError."""
    eight = [f"t{i}" for i in range(8)]
    assert validate_tags("by_ai", eight, max_total=9) == ["by_ai"] + eight
    with pytest.raises(DomainError):
        validate_tags("by_ai", [f"t{i}" for i in range(9)], max_total=9)


def test_dedup_and_stripping():
    """Дубли схлопываются, «#» и пробелы срезаются — и на дефолте, и на 9."""
    assert validate_tags("by_ai", [" ui ", "#ui", "", "ui"]) == ["by_ai", "ui"]
    tags = [" ui ", "#ui"] + [f"t{i}" for i in range(7)]
    assert validate_tags("by_ai", tags, max_total=9) == ["by_ai", "ui"] + [
        f"t{i}" for i in range(7)
    ]
