"""Уборка ресурсов проб по реестру qa_resource (СТ FNR_18 4.2.3).

Требование владельца 11.12.2026: «по итогам тестов лишние контейнеры чистятся» —
при ЛЮБОМ исходе прогона (успех, отказ, обрыв, свип пульса). Исполнитель —
демон, не агент: агент умирает вместе с сессией, реестр переживает её.

Механика: тик демона находит прогоны, недавно закрытые с открытыми записями
реестра, и гасит ресурсы ПО-ОДНОМУ — отказ одного не топит остальные,
неудачный остаётся открытым (доберёт дозор). Ресурсы живого контура убирать
запрещено (СТ §4.2.3.2 п.4): сомнительное — пропуск и вопрос владельцу.
demo_data автоматом не удаляются — тоже пропуск (решение владельца).

Вне транзакции закрытия прогона: docker-команды медленные, тик — отдельная
ступень с индивидуальными коммитами по записям.
"""

from __future__ import annotations

import asyncio
import re
import uuid

import sqlalchemy as sa
from repository.models import QaResource
from sqlalchemy.ext.asyncio import AsyncSession

REAP_TIMEOUT_SECONDS = 60

# имена живого контура: ресурсы с такими ссылками уборке не подлежат
_LIVE_CONTOUR_RE = re.compile(r"ai-harness-", re.IGNORECASE)
_LIVE_NAMES = {"daemon", "backend", "frontend", "postgres", "litellm", "adminer"}
# имя базы — только безопасный алфавит (ref приходит из реестра, а реестр
# пишут агенты; экранирования идентификатора мало, алфавит — надёжнее)
_DB_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,62}$")


def is_live_contour(ref: str) -> bool:
    """Ссылка указывает на живой контур? (пропуск с вопросом владельцу)"""
    name = (ref or "").strip().lower()
    if not name:
        return True  # пустое — сомнительное
    if _LIVE_CONTOUR_RE.search(name):
        return True
    return name in _LIVE_NAMES


async def run_reap_command(kind: str, ref: str) -> None:
    """Гасит один ресурс; неуспех — исключение (запись остаётся открытой).
    Отдельная функция — тесты подменяют её (без docker в юнит-прогоне)."""

    async def run(*args: str) -> None:
        proc = await asyncio.create_subprocess_exec(
            *args,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            _, stderr = await asyncio.wait_for(proc.communicate(), REAP_TIMEOUT_SECONDS)
        except asyncio.TimeoutError:
            proc.kill()
            raise RuntimeError(f"таймаут уборки {kind} {ref}")
        if proc.returncode != 0:
            raise RuntimeError(
                f"{kind} {ref}: код {proc.returncode}: {stderr.decode(errors='replace')[:200]}"
            )

    if kind == "container":
        await run("docker", "rm", "-f", ref)
    elif kind == "stack":
        # стек пробы — compose-проект задачи; down -v сносит и его тома
        await run("docker", "compose", "-p", ref, "down", "-v", "--remove-orphans")
    elif kind == "image":
        await run("docker", "rmi", ref)
    elif kind == "database":
        if not _DB_NAME_RE.match(ref):
            raise RuntimeError(f"имя базы вне безопасного алфавита: {ref[:60]}")
        await run(
            "docker",
            "exec",
            "ai-harness-postgres",
            "psql",
            "-U",
            "harness",
            "-d",
            "postgres",
            "-c",
            f'DROP DATABASE IF EXISTS "{ref}"',
        )
    else:  # demo_data — автоматом не трогаем (решение владельца)
        raise RuntimeError(f"тип {kind} убирается вручную — пропуск уборки")


async def reap_run_resources(session: AsyncSession, run_id) -> dict:
    """Гасит открытые ресурсы одного закрытого прогона; по-ресурсные коммиты.
    Возвращает {reaped: [ref…], skipped: [{ref, why}…], failed: [ref…]}."""
    rows = (
        await session.execute(
            sa.select(QaResource).where(QaResource.run_id == run_id, QaResource.reaped_at.is_(None))
        )
    ).scalars()
    result: dict = {"reaped": [], "skipped": [], "failed": []}
    for row in rows:
        if is_live_contour(row.ref) or row.kind == "demo_data":
            result["skipped"].append(
                {
                    "ref": row.ref,
                    "why": "живой контур"
                    if is_live_contour(row.ref)
                    else "demo_data — решение владельца",
                }
            )
            continue
        try:
            await run_reap_command(row.kind, row.ref)
        except Exception as err:  # noqa: BLE001 — отказ одного не топит остальные
            result["failed"].append(row.ref)
            await session.execute(
                sa.text("UPDATE qa_resource SET note = :n WHERE id = :i AND reaped_at IS NULL"),
                {"n": f"уборка не удалась: {str(err)[:180]}", "i": str(row.id)},
            )
            await session.commit()
            continue
        row.reaped_at = sa.func.now()
        row.reaped_by = "run_close"
        await session.commit()
        result["reaped"].append(row.ref)
    return result


async def reap_recently_closed(session: AsyncSession, maker, window_seconds: int = 300) -> dict:
    """Тик-шаг уборки: прогоны, закрытые в окне, с открытыми записями реестра.
    Ключ qa.cleanup_enabled=false — режим диагностики, уборка спит."""
    enabled = (
        await session.execute(
            sa.text("SELECT value FROM app_setting WHERE key = 'qa.cleanup_enabled'")
        )
    ).scalar_one_or_none()
    if enabled == "false":
        return {"reaped": [], "skipped": [], "failed": [], "disabled": True}
    run_ids = (
        await session.execute(
            sa.text(
                "SELECT DISTINCT qr.run_id FROM qa_resource qr "
                "JOIN task_run tr ON tr.id = qr.run_id "
                "WHERE qr.reaped_at IS NULL "
                "AND tr.finished_at > now() - make_interval(secs => :w)"
            ),
            {"w": window_seconds},
        )
    ).scalars()
    summary: dict = {"reaped": [], "skipped": [], "failed": []}
    for rid in run_ids:
        partial = await reap_run_resources(
            session, rid if isinstance(rid, uuid.UUID) else uuid.UUID(str(rid))
        )
        for key in ("reaped", "skipped", "failed"):
            summary[key].extend(partial[key])
    return summary


async def nightly_orphan_sweep(session: AsyncSession) -> dict:
    """Ночной дозор (СТ FNR_18 4.2.4), раз в сутки: осиротевшие записи реестра
    (прогон закрыт или удалён, отметки уборки нет, возраст сверх порога) и
    незарегистрированный мусор по конвенциям имён (Exited-контейнеры проектов
    задач harness-*). Живой контур, demo_data и защищённые имена не трогаются;
    сомнительное остаётся открытым. Ключ qa.orphan_sweep_enabled=false — спит."""
    import datetime as dt

    async def get_setting(key: str, default: str) -> str:
        val = (
            await session.execute(
                sa.text("SELECT value FROM app_setting WHERE key = :k"), {"k": key}
            )
        ).scalar_one_or_none()
        return val if val is not None else default

    if await get_setting("qa.orphan_sweep_enabled", "true") == "false":
        return {"disabled": True}
    today = dt.datetime.now(dt.timezone.utc).date().isoformat()
    if await get_setting("qa.orphan_sweep_last", "") == today:
        return {"skipped_today": True}
    try:
        age_hours = int(await get_setting("qa.orphan_age_hours", "24"))
    except ValueError:
        age_hours = 24
    protected = [
        p.strip().lower()
        for p in (await get_setting("qa.orphan_protected_names", "fnr8,uatdb")).split(",")
        if p.strip()
    ]
    result: dict = {"registry": [], "containers": [], "skipped": [], "failed": []}
    cutoff = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=age_hours)

    # 1) осиротевшие записи реестра
    rows = (
        await session.execute(
            sa.select(QaResource).where(
                QaResource.reaped_at.is_(None),
                QaResource.registered_at < cutoff,
                sa.or_(
                    QaResource.run_id.is_(None),
                    sa.text(
                        "EXISTS (SELECT 1 FROM task_run tr WHERE tr.id = qa_resource.run_id "
                        "AND tr.finished_at IS NOT NULL)"
                    ),
                ),
            )
        )
    ).scalars()
    for row in rows:
        if is_live_contour(row.ref) or row.kind == "demo_data":
            result["skipped"].append(row.ref)
            continue
        try:
            await run_reap_command(row.kind, row.ref)
        except Exception as err:  # noqa: BLE001 — неудачный остаётся открытым
            result["failed"].append(row.ref)
            await session.execute(
                sa.text("UPDATE qa_resource SET note = :n WHERE id = :i AND reaped_at IS NULL"),
                {"n": f"дозор: уборка не удалась: {str(err)[:160]}", "i": str(row.id)},
            )
            await session.commit()
            continue
        row.reaped_at = sa.func.now()
        row.reaped_by = "nightly"
        await session.commit()
        result["registry"].append(row.ref)

    # 2) незарегистрированный мусор: Exited-контейнеры проектов задач harness-*
    try:
        proc = await asyncio.create_subprocess_exec(
            "docker",
            "ps",
            "-a",
            "--filter",
            "name=harness-",
            "--filter",
            "status=exited",
            "--format",
            "{{.Names}}",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        names_out, _ = await asyncio.wait_for(proc.communicate(), 30)
        names = [n.strip() for n in names_out.decode().splitlines() if n.strip()]
    except Exception:  # noqa: BLE001 — docker недоступен: контейнерный шаг пропускается
        names = []
    for name in names:
        low = name.lower()
        if any(p in low for p in protected) or is_live_contour(name):
            result["skipped"].append(name)
            continue
        try:
            await run_reap_command("container", name)
            result["containers"].append(name)
        except Exception as err:  # noqa: BLE001
            result["failed"].append(f"{name}: {str(err)[:80]}")

    await session.execute(
        sa.text(
            "INSERT INTO app_setting (key, value) VALUES ('qa.orphan_sweep_last', :v) "
            "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value"
        ),
        {"v": today},
    )
    await session.commit()
    return result
