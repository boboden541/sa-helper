"""Назначение задачи «Проверки приёмки» (СТ FNR-22 4.2.4 п.1).

Матрица назначений — тип → статус → агенты; тега в ней нет. Профиль
«Подготовщик приёмки» (агент с навыком acceptance-preparation) стоит в матрице
рядом с разработчиком: задачу с тегом acceptance ведёт он, остальные задачи
он не ведёт никогда — исполнитель детей не готовит их проверки и наоборот.
Если профиля на статусе нет (живая база до выкатки), задача приёмки идёт по
матрице как обычно.
"""

from __future__ import annotations

import sqlalchemy as sa
from repository.models import AgentProfile, Tag, TaskTag

from daemon.acceptance import ACCEPTANCE_TAG

ACCEPTANCE_SKILL = "acceptance-preparation"


async def acceptance_routing(session, task_ids: list) -> tuple[set[str], set[str]]:
    """(агенты-подготовщики приёмки, задачи с тегом acceptance) — пакетно на тик."""
    profiles = (await session.execute(sa.select(AgentProfile.user_id, AgentProfile.skills))).all()
    agents = {str(uid) for uid, skills in profiles if skills and ACCEPTANCE_SKILL in skills}
    tasks: set[str] = set()
    if agents and task_ids:
        rows = await session.execute(
            sa.select(TaskTag.task_id)
            .join(Tag, Tag.id == TaskTag.tag_id)
            .where(TaskTag.task_id.in_(task_ids), sa.func.lower(Tag.label) == ACCEPTANCE_TAG)
        )
        tasks = {str(r[0]) for r in rows.all()}
    return agents, tasks


def route_agents(agent_rows: list | None, is_acceptance: bool, acc_agents: set[str]) -> list:
    """Строки матрицы (user_id, mode, position) для задачи с учётом приёмки."""
    if not agent_rows or not acc_agents:
        return agent_rows or []
    own = [r for r in agent_rows if str(r[0]) in acc_agents]
    rest = [r for r in agent_rows if str(r[0]) not in acc_agents]
    return own if (is_acceptance and own) else rest
