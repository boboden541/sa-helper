"""Встроенный конвейер «Задачи на анализ» = FNR Pipeline из README: один этап —
один статус, один агент-роль и одна команда этапа первым инструментом; на
«На утверждении» агентов нет — задача ждёт человека без повторных прогонов."""

from __future__ import annotations

from pathlib import Path

import sqlalchemy as sa
import yaml
from domain.flowvalidation.validator import FlowDraft, validate_draft
from repository.models import AgentProfile, User

from db.seeds.flow_seed import ALIAS_COLUMNS
from db.seeds.seed_dev import AGENT_SKILLS, DEFAULT_MATRIX, PRESET_AGENTS

PRESET = Path(__file__).resolve().parents[2] / "db" / "seeds" / "flow_presets" / "analyse_task.yaml"

# этап конвейера → агент, который его ведёт
STAGES = {
    "todo": "Аналитик-постановщик",
    "audit": "Аудитор домена",
    "in_progress": "Проектировщик решений",
    "debate": "Архитектор-дебаты",
    "review_ready": "Системный аналитик",
    "in_review": "Валидатор спецификации",
}


def _definition() -> dict:
    return yaml.safe_load(PRESET.read_text(encoding="utf-8"))


def test_builtin_preset_is_valid_and_wait_status_is_manual():
    definition = _definition()
    result = validate_draft(
        FlowDraft(
            statuses=[
                {
                    **s,
                    "alias": s.get("alias", "x"),
                    "is_entry": s.get("entry", False),
                    "is_terminal": s.get("terminal", False),
                    "is_blocking": s.get("blocking", False),
                }
                for s in definition["statuses"]
            ],
            transitions=definition["transitions"],
        )
    )
    assert result.ok, result.errors
    assert not result.warnings, result.warnings
    outgoing: dict[str, list[str]] = {}
    for tr in definition["transitions"]:
        outgoing.setdefault(tr["from"], []).append(tr["runner"])
    assert set(outgoing["approve"]) == {"human"}, "утверждение и возврат — только человек"
    assert {s["key"] for s in definition["statuses"]} >= set(STAGES) | {"approve"}


def test_preset_columns_exist_and_stage_has_own_column():
    """Каждый alias пресета — известный сиду ключ колонки (иначе сброс к пресету
    падает с KeyError), и этапы конвейера расходятся по собственным колонкам:
    при фильтре по типу «Анализ» конвейер виден по этапам."""
    statuses = _definition()["statuses"]
    keys = {key for key, _label, _color, _pos in ALIAS_COLUMNS}
    assert {s["alias"] for s in statuses if "alias" in s} <= keys
    stage_columns = {s["alias"] for s in statuses if s["key"] in STAGES}
    assert len(stage_columns) == len(STAGES), "один этап — одна колонка"


def test_default_matrix_follows_preset_stages():
    statuses = {s["key"] for s in _definition()["statuses"]}
    analyse = DEFAULT_MATRIX["analyse_task"]
    assert [status for status, _agent, _mode in analyse] == list(STAGES), "этапы в порядке flow"
    agents = {name for name, _role in PRESET_AGENTS}
    for status, agent, _mode in analyse:
        assert status in statuses, f"матрица ссылается на отсутствующий статус {status}"
        assert agent in agents
        first = AGENT_SKILLS[agent][0]
        assert first.startswith(("fnr-", "validate-doc")), f"{agent}: команда этапа первой"
    assert "approve" not in {status for status, _a, _m in analyse}, "на утверждении агентов нет"


async def test_seeded_agents_carry_stage_commands(session):
    rows = (
        await session.execute(
            sa.select(User.name, AgentProfile.skills, AgentProfile.is_preset).join(
                AgentProfile, AgentProfile.user_id == User.id
            )
        )
    ).all()
    by_name = {name: (skills or [], preset) for name, skills, preset in rows}
    for agent in STAGES.values():
        skills, preset = by_name[agent]
        assert preset is True
        assert skills == AGENT_SKILLS[agent]
