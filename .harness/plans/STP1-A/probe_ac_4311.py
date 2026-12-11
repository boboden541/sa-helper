"""Живая проба AC-4.3.1.1 (STP1-A): изолированное исполнение production-шага
остановки прогонов ветки AH-286 против живой БД.

Что делает:
  1) снапшот ДО (незавершённые прогоны + хроника 4 задач);
  2) тик 1: реальный Daemon ветки, вызов ТОЛЬКО шага _tick_stops (фаза A
     размечает; фаза B инертна — реестр _active пуст, return 0);
  3) снапшот ПОСЛЕ-1; пауза 35 c (> tick_seconds=30);
  4) тик 2 — идемпотентность (повторный тик не меняет время/хронику);
  5) снапшот ПОСЛЕ-2;
  6) откат: снять разметку прогонов, размеченных пробой (прецедент STP2-B);
  7) финальный снапшот (все незавершённые прогоны снова без запроса).

Запуск: cwd = worktree AH-286/ai-harness, DATABASE_URL окружения.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import os
import pathlib
import sys
import uuid

import sqlalchemy as sa

HERE = pathlib.Path(__file__).resolve().parent
WORKTREE = pathlib.Path(
    "/app/host-home/Desktop/my_projects/sa-helper-github/sa-helper/.harness/worktrees/AH-286/ai-harness"
)
sys.path.insert(0, str(WORKTREE / "backend/src"))
sys.path.insert(0, str(WORKTREE))

os.environ.setdefault(
    "DATABASE_URL", "postgresql+asyncpg://harness:harness@postgres:5432/ai_harness"
)

from database import get_sessionmaker  # noqa: E402
from daemon.scheduler.scheduler import Daemon  # noqa: E402
from daemon.config import load_daemon_settings  # noqa: E402

RUNS_SQL = sa.text(
    """
    SELECT p.mnemonic AS project, p.paused AS proj_paused, t.code AS task,
           u.name AS agent, u.is_chat_bot, r.id AS run_id, r.attempt_no,
           r.started_at, r.heartbeat_at, r.stop_requested_at, r.stopped_at,
           r.finished_at
    FROM task_run r
    JOIN task t ON t.id = r.task_id
    JOIN project p ON p.id = t.project_id
    JOIN "user" u ON u.id = r.agent_id
    WHERE r.finished_at IS NULL
    ORDER BY p.mnemonic, t.code
    """
)
CHRON_SQL = sa.text(
    """
    SELECT t.code AS task, c.event_type, count(*) AS n, max(c.created_at) AS last_at
    FROM chronicle c JOIN task t ON t.id = c.task_id
    WHERE t.code IN ('STP1-A', 'STP2-D', 'STP2-D-FGN', 'AH-282')
    GROUP BY t.code, c.event_type ORDER BY t.code, c.event_type
    """
)
PULSE_SQL = sa.text("SELECT value FROM app_setting WHERE key = 'daemon:heartbeat'")

TARGET_RUNS = {
    "2080d5f1-a996-49a4-a448-04bee21c7076",  # STP1-A (я)
    "4e892b64-e46b-4bae-9391-fad16134455e",  # STP2-D
    "6d29dab4-4c41-4c38-835e-781af9539bef",  # STP2-D-FGN
}


def dump(rows) -> list[dict]:
    out = []
    for r in rows:
        d = dict(r._mapping)
        for k, v in d.items():
            if hasattr(v, "isoformat"):
                d[k] = v.isoformat()
            elif not isinstance(v, (str, int, float, bool)) and v is not None:
                d[k] = str(v)
        out.append(d)
    return out


async def snapshot(maker, label: str) -> dict:
    async with maker() as s:
        runs = dump((await s.execute(RUNS_SQL)).all())
        chron = dump((await s.execute(CHRON_SQL)).all())
        pulse = (await s.execute(PULSE_SQL)).scalar_one_or_none()
    snap = {"label": label, "at": dt.datetime.now(dt.timezone.utc).isoformat(), "daemon_pulse": pulse, "runs": runs, "chronicle": chron}
    (HERE / f"snap_{label}.json").write_text(json.dumps(snap, ensure_ascii=False, indent=1))
    print(f"--- snapshot {label} @ {snap['at']} (daemon_pulse={pulse})")
    for r in runs:
        print(f"    {r['project']:<5} paused={str(r['proj_paused']):<5} {r['task']:<12} "
              f"stop_req={'SET' if r['stop_requested_at'] else 'NULL':<4} stopped={'SET' if r['stopped_at'] else 'NULL'}")
    return snap


async def run_step(maker, daemon: Daemon, n: int) -> tuple[int, int]:
    async with maker() as s:
        cfg = await load_daemon_settings(s)
        requested, stopped = await daemon._tick_stops(s, cfg)
        await s.commit()
    print(f"=== шаг _tick_stops (тик {n}): stop_requested={requested}, stopped={stopped} "
          f"(реестр демона: {len(daemon._active)} прогонов)")
    return requested, stopped


async def main() -> int:
    maker = get_sessionmaker()
    stub = type("StubRunner", (), {"can_deliver_stop": True})()
    daemon = Daemon(maker, stub)  # _active пуст — фаза B инертна by design

    before = await snapshot(maker, "before")
    mine = next(r for r in before["runs"] if r["task"] == "STP1-A")
    foreign = next(r for r in before["runs"] if r["task"] == "AH-282")
    assert mine["stop_requested_at"] is None, "до пробы мой прогон должен быть без запроса"
    assert foreign["stop_requested_at"] is None, "до пробы чужой прогон должен быть без запроса"

    r1, s1 = await run_step(maker, daemon, 1)
    after1 = await snapshot(maker, "after1")
    mine1 = next(r for r in after1["runs"] if r["task"] == "STP1-A")
    foreign1 = next(r for r in after1["runs"] if r["task"] == "AH-282")
    ok_mark = mine1["stop_requested_at"] is not None
    ok_foreign = foreign1["stop_requested_at"] is None
    print(f"=== AC-4.3.1.1 после тика 1: мой(STP1-A) размечен={ok_mark}, "
          f"чужой(AH-282, проект без паузы) NULL={ok_foreign}, requested={r1}")

    await asyncio.sleep(35)  # больше tick_seconds=30 — гарантированно новый тик

    r2, s2 = await run_step(maker, daemon, 2)
    after2 = await snapshot(maker, "after2")
    mine2 = next(r for r in after2["runs"] if r["task"] == "STP1-A")
    ok_same = mine2["stop_requested_at"] == mine1["stop_requested_at"]
    ok_no_dup = chron_total(after1) == chron_total(after2)
    print(f"=== AC-4.3.1.1 после тика 2: время запроса не изменилось={ok_same}, "
          f"хроника не задублирована={ok_no_dup}, requested={r2}, stopped={s2}")

    # откат: снять разметку, поставленную пробой (только незавершённые, без stopped_at)
    from repository.models import TaskRun

    async with maker() as s:
        res = await s.execute(
            sa.update(TaskRun)
            .where(
                TaskRun.id.in_([uuid.UUID(x) for x in TARGET_RUNS]),
                TaskRun.stop_requested_at.is_not(None),
                TaskRun.stopped_at.is_(None),
            )
            .values(stop_requested_at=None)
        )
        await s.commit()
        print(f"=== откат: размечено обратно (stop_requested_at=NULL): {res.rowcount} прогон(ов)")

    final = await snapshot(maker, "final")
    all_clear = all(r["stop_requested_at"] is None and r["stopped_at"] is None for r in final["runs"])
    print(f"=== финал: все незавершённые прогоны без запроса и без остановки={all_clear}")

    verdict = {
        "requested_tick1": r1, "stopped_tick1": s1, "requested_tick2": r2, "stopped_tick2": s2,
        "marked_mine": ok_mark, "foreign_null": ok_foreign,
        "timestamp_stable": ok_same, "chronicle_not_duplicated": ok_no_dup,
        "rollback_rowcount": res.rowcount, "final_all_clear": all_clear,
    }
    (HERE / "verdict.json").write_text(json.dumps(verdict, ensure_ascii=False, indent=1))
    print("VERDICT:", json.dumps(verdict, ensure_ascii=False))
    return 0 if (ok_mark and ok_foreign and ok_same and ok_no_dup and all_clear and r2 == 0 and s1 == 0 and s2 == 0) else 1


def chron_total(snap: dict) -> int:
    return sum(c["n"] for c in snap["chronicle"])


sys.exit(asyncio.run(main()))
