"""Публикация схемы истории с гейтом пакета приёмки (FNR-22 4.2.5) — обёртка
для запуска с хоста: DATABASE_URL=... .venv/bin/python scripts/fnr22_story_flow.py
[--dry-run]. Логика — db/seeds/fnr22_story_flow.py (она же в образах)."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from db.seeds.fnr22_story_flow import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1:])))
