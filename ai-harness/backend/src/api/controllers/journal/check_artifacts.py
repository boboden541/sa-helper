"""Файлы отчёта визуальной сверки и дизайн-ревью (СТ FNR-22 4.3.2, 5.2): снимки
«эталон / сервис / разница», JSON отчёта, журнал ревьюера; у командных проверок —
полный вывод log.txt и доказательства случаев (решение владельца 30.12).

Отдаётся только файл, перечисленный в артефактах этой проверки, и только из
каталога отчётов проекта (.harness/reports) — обход путей невозможен."""

from __future__ import annotations

from pathlib import Path

import sqlalchemy as sa
from fastapi import APIRouter, Depends, Query
from fastapi.responses import FileResponse
from repository.models import Project, Task, TaskCheck, User
from sqlalchemy.ext.asyncio import AsyncSession

from api.deps import get_actor, get_session
from api.middleware.errors import ApiError

router = APIRouter()

REPORTS_DIR = ".harness/reports"
_MEDIA = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".json": "application/json",
    ".md": "text/markdown; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
}


def artifact_paths(artifacts: dict | None) -> set[str]:
    """Пути файлов, которые объявила проверка (относительно корня проекта)."""
    art = artifacts or {}
    out: set[str] = set()
    for key in ("report", "log", "input"):
        if isinstance(art.get(key), str):
            out.add(art[key])
    for img in art.get("images") or []:
        if isinstance(img, dict):
            out |= {v for k, v in img.items() if k != "scenario" and isinstance(v, str)}
    for sc in art.get("scenarios") or []:
        if isinstance(sc, dict):
            out |= {v for v in (sc.get("images") or {}).values() if isinstance(v, str)}
    for case in art.get("cases") or []:
        for ev in (case.get("evidence") or []) if isinstance(case, dict) else []:
            if isinstance(ev, dict) and isinstance(ev.get("path"), str):
                out.add(ev["path"])
    return out


def resolve_artifact(root: str, rel: str, declared: set[str]) -> Path | None:
    """Файл артефакта или None (не объявлен, вне .harness/reports, нет файла)."""
    if rel not in declared or Path(rel).suffix.lower() not in _MEDIA:
        return None
    base = (Path(root) / REPORTS_DIR).resolve()
    full = (Path(root) / rel).resolve()
    if not full.is_relative_to(base) or not full.is_file():
        return None
    return full


@router.get("/tasks/{code}/checks/{check_id}/artifact")
async def check_artifact(
    code: str,
    check_id: str,
    path: str = Query(min_length=1, max_length=500),
    session: AsyncSession = Depends(get_session),
    actor: User = Depends(get_actor),
):
    from infrastructure.paths import host_to_container, task_repo_root

    from api._params import uuid_or_400

    cid = uuid_or_400(check_id, "Проверка")
    row = (
        await session.execute(
            sa.select(TaskCheck, Task)
            .join(Task, Task.id == TaskCheck.task_id)
            .where(TaskCheck.id == cid, Task.code == code.upper())
        )
    ).first()
    if row is None:
        raise ApiError(404, "Проверка не найдена")
    check, task = row
    project = await session.get(Project, task.project_id)
    if project is None or not project.path:
        raise ApiError(404, "Файл отчёта не найден")
    root = host_to_container(task_repo_root(project.path, task.repo_path))
    full = resolve_artifact(root, path, artifact_paths(check.artifacts))
    if full is None:
        raise ApiError(404, "Файл отчёта не найден")
    return FileResponse(
        full,
        media_type=_MEDIA[full.suffix.lower()],
        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
    )
