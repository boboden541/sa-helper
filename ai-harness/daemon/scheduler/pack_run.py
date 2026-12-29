"""Состав и исполнение пачки пакета приёмки истории: что охранять перед
вливанием и как гонять проверки (визуальные сверки — параллельно)."""

from __future__ import annotations

import asyncio

from usecase.story.story_pack import PackBatch

from daemon.checks import CheckDef, CheckOutcome

SCOPE_CHECK = "pack-scope"


def guarded_checks(
    defs: list[CheckDef], baseline: PackBatch | None
) -> tuple[list[CheckDef], list[CheckDef]]:
    """(охраняемые, не запускаемые) перед вливанием: остановить вливание может
    только поломка зелёного на ветке истории (regressions) — красное «ещё не
    сделано» перед вливанием не гоняется, его даст пакет ветки истории после.
    Пачки ветки истории ещё нет — охраняется всё."""
    if baseline is None:
        return list(defs), []
    before = baseline.by_check()
    keep = [d for d in defs if d.id[:32] in before and before[d.id[:32]].green]
    return keep, [d for d in defs if d not in keep]


def scope_row(guarded: list[CheckDef], idle: list[CheckDef]) -> CheckOutcome:
    names = ", ".join(d.title for d in idle[:8]) + (" и др." if len(idle) > 8 else "")
    return CheckOutcome(
        check=SCOPE_CHECK,
        title="Охват проверки перед вливанием",
        passed=True,
        detail=(
            f"Охраняются зелёные на ветке истории: {len(guarded)}. Не запускались — ещё "
            f"красные на ветке истории, вливание не останавливают: {len(idle)} ({names}); "
            "их результат даст пакет ветки истории после вливания"
        ),
    )


async def run_pack_checks(defs: list, run_one, parallel: int) -> list:
    """Первая проверка — одна: общая подготовка копии (установка зависимостей)
    не идёт наперегонки. Дальше визуальные сверки — на подставных данных, стенд
    не трогают — по `parallel` одновременно, остальные — по очереди рядом с
    ними. Порядок результатов — как в декларации; parallel ≤ 1 — всё по очереди."""
    results: list = [None] * len(defs)
    if not defs:
        return results
    results[0] = await run_one(defs[0])
    rest = list(enumerate(defs))[1:]
    if parallel <= 1:
        for i, d in rest:
            results[i] = await run_one(d)
        return results
    lanes = asyncio.Semaphore(parallel)

    async def visual(i: int, d) -> None:
        async with lanes:
            results[i] = await run_one(d)

    async def chain() -> None:
        for i, d in rest:
            if d.kind != "visual":
                results[i] = await run_one(d)

    async with asyncio.TaskGroup() as group:  # сбой одной гасит остальные — без сирот
        group.create_task(chain())
        for i, d in rest:
            if d.kind == "visual":
                group.create_task(visual(i, d))
    return results
