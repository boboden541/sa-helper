# -*- coding: utf-8 -*-
"""Замер расхода конвейера по истории (решение владельца 25.12.2026, этап C).

Источники: task_run (БД) и транскрипты сессий агентов
(.harness/agent-transcripts — том демона). Выход: сводка в stdout и JSON
рядом (--out). Метрики — те же, что в разборе AH-384
(redesign-2026-12/experiment/sessions-analysis.md), чтобы сравнивать истории.

    python scripts/session_report.py AH-384 --out /tmp/ah384.json
    python scripts/session_report.py AH-400 --compare docs/.../ah384.json

БД: DATABASE_URL (как у бэкенда) или psql через docker exec ai-harness-postgres.
"""

from __future__ import annotations

import argparse
import collections
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TRANSCRIPTS = ROOT / ".harness" / "agent-transcripts"
WEIGHT = 0.1
SQL = """
select r.session_id, t.code, u.name, r.status_key, r.outcome, coalesce(r.reason_code,''),
       r.input_tokens, r.output_tokens, r.cache_tokens,
       extract(epoch from (coalesce(r.finished_at, now()) - r.started_at))::int
from task_run r join task t on t.id = r.task_id join "user" u on u.id = r.agent_id
left join task s on s.id = t.story_id
where t.code = '{code}' or s.code = '{code}'
order by r.started_at
"""
_CODE_RE = re.compile(r"^[A-Z][A-Z0-9]*-\d+$")


def fetch_runs(code: str) -> list[dict]:
    if not _CODE_RE.match(code):
        raise SystemExit(f"неверный код истории: {code}")
    out = subprocess.run(
        [
            "docker",
            "exec",
            "ai-harness-postgres",
            "psql",
            "-U",
            "harness",
            "-d",
            "ai_harness",
            "-tA",
            "-F",
            "|",
            "-c",
            SQL.format(code=code),
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    runs = []
    for line in out.splitlines():
        p = line.split("|")
        if len(p) < 10:
            continue
        runs.append(
            {
                "session": p[0],
                "code": p[1],
                "agent": p[2],
                "stage": p[3],
                "outcome": p[4] or "running",
                "reason": p[5],
                "in": int(p[6]),
                "out": int(p[7]),
                "cache": int(p[8]),
                "sec": int(p[9] or 0),
            }
        )
    return runs


def session_turns(session_id: str) -> dict:
    """Ходы сессии по уникальным message.id и правки файлов."""
    if not session_id:
        return {}
    files = list(TRANSCRIPTS.glob(f"*/{session_id}.jsonl"))
    if not files:
        return {}
    turns, edits, reads = set(), 0, 0
    for line in files[0].open(encoding="utf-8"):
        try:
            d = json.loads(line)
        except json.JSONDecodeError:
            continue
        if d.get("type") != "assistant":
            continue
        m = d["message"]
        turns.add(m.get("id"))
        for b in m.get("content") or []:
            if b.get("type") == "tool_use":
                edits += b.get("name") in ("Edit", "Write", "MultiEdit")
                reads += b.get("name") == "Read"
    return {"turns": len(turns), "edits": edits, "reads": reads}


def report(code: str) -> dict:
    runs = fetch_runs(code)
    by_agent = collections.defaultdict(lambda: {"runs": 0, "raw": 0, "weighted": 0.0})
    by_task = collections.defaultdict(lambda: {"runs": 0, "raw": 0, "hours": 0.0})
    outcomes = collections.Counter()
    no_edit_sessions, no_edit_raw, turns_total = 0, 0, 0
    for r in runs:
        raw = r["in"] + r["out"] + r["cache"]
        w = r["in"] + r["out"] + WEIGHT * r["cache"]
        a = by_agent[r["agent"]]
        a["runs"] += 1
        a["raw"] += raw
        a["weighted"] += w
        t = by_task[r["code"]]
        t["runs"] += 1
        t["raw"] += raw
        t["hours"] += r["sec"] / 3600
        outcomes[f"{r['outcome']}/{r['reason'] or '-'}"] += 1
        st = session_turns(r["session"])
        turns_total += st.get("turns", 0)
        if r["agent"] == "Разработчик" and st and st.get("edits", 0) == 0:
            no_edit_sessions += 1
            no_edit_raw += raw
    raw_total = sum(a["raw"] for a in by_agent.values())
    return {
        "story": code,
        "runs": len(runs),
        "raw": raw_total,
        "weighted": round(sum(a["weighted"] for a in by_agent.values())),
        "turns": turns_total,
        "children": len([c for c in by_task if c != code]),
        "by_agent": by_agent,
        "by_task": by_task,
        "outcomes": dict(outcomes),
        "dev_sessions_without_edits": {"count": no_edit_sessions, "raw": no_edit_raw},
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("story")
    ap.add_argument("--out")
    ap.add_argument("--compare")
    args = ap.parse_args()
    rep = report(args.story.upper())
    m = 1e6
    print(f"{rep['story']}: прогонов {rep['runs']}, детей {rep['children']}, ходов {rep['turns']}")
    print(f"токены: {rep['raw'] / m:.1f}M сырых / {rep['weighted'] / m:.1f}M взвешенных")
    if rep["children"]:
        print(f"на ребёнка: {rep['raw'] / m / rep['children']:.1f}M сырых")
    for name, a in sorted(rep["by_agent"].items(), key=lambda kv: -kv[1]["raw"]):
        print(f"  {name:22} прогонов {a['runs']:3}  {a['raw'] / m:6.1f}M")
    ne = rep["dev_sessions_without_edits"]
    print(f"сессий разработчика без правок: {ne['count']} ({ne['raw'] / m:.1f}M)")
    if args.compare:
        base = json.loads(Path(args.compare).read_text(encoding="utf-8"))
        for key in ("raw", "weighted", "runs"):
            b, n = base.get(key) or 0, rep[key]
            print(f"  {key}: {b} → {n} ({(n / b - 1) * 100:+.0f}%)" if b else f"  {key}: {n}")
    if args.out:
        Path(args.out).write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
