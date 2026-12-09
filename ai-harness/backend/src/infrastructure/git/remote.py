"""Чтение origin-remote проекта и конвертация в веб-ссылку (карточка задачи,
решение владельца 09.12.2026 «ссылка на github в карточке»)."""

from __future__ import annotations

import asyncio
import re
from urllib.parse import urlparse

from infrastructure.paths import host_to_container, task_repo_root
from sqlalchemy.ext.asyncio import AsyncSession


async def origin_url(session: AsyncSession, project_id, repo_path: str | None) -> str | None:
    """URL origin-remote целевого репозитория проекта (git remote get-url).
    Не-git проект / нет origin — None."""
    from repository.models import Project

    project = await session.get(Project, project_id)
    if project is None or not project.path:
        return None
    root = host_to_container(task_repo_root(project.path, repo_path))
    try:
        proc = await asyncio.create_subprocess_exec(
            "git",
            "remote",
            "get-url",
            "origin",
            cwd=str(root),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        out, _err = await asyncio.wait_for(proc.communicate(), timeout=10)
    except Exception:  # noqa: BLE001 — не-git/нет git: ссылки нет
        return None
    if proc.returncode != 0:
        return None
    return out.decode(errors="replace").strip() or None


def web_url(remote: str | None) -> str | None:
    """git@github.com:owner/repo.git / ssh://… / https://… → https://github.com/owner/repo.
    Другие хосты конвертируются так же (gitlab и пр.); нераспознанное — None."""
    if not remote:
        return None
    url = remote.strip()
    m = re.match(r"^git@([^:]+):(.+?)(?:\.git)?/?$", url)
    if m:
        return f"https://{m.group(1)}/{m.group(2)}"
    parsed = urlparse(url)
    if parsed.scheme in ("http", "https", "ssh") and parsed.hostname and parsed.path:
        path = parsed.path.strip("/")
        if path.endswith(".git"):
            path = path[: -len(".git")]
        return f"https://{parsed.hostname}/{path}"
    return None


async def origin_web_url(session: AsyncSession, project_id, repo_path: str | None) -> str | None:
    """Веб-ссылка на репозиторий проекта (для карточки задачи)."""
    return web_url(await origin_url(session, project_id, repo_path))
