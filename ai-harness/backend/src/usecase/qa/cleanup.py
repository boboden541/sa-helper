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
import datetime as dt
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

# клон-нода историй о конвейере (FNR-20): конвенция имён — проект клона
# «harness-<КОД>-clone», том данных — «<проект>_pgdata». Дозор не удаляет
# их сам: незарегистрированные старше порога — вопрос владельцу (СТ FNR-20
# 4.2.1; автоудаление сомнительного запрещено)
_CLONE_VOLUME_RE = re.compile(r"^harness-[a-z0-9_.-]+-clone", re.IGNORECASE)
_CLONE_NOTIFY_CODE = "DAEMON"
_CLONE_NOTIFY_EVENT = "orphan_clone_resources"
_CLONE_VOLUME_SUFFIX = "_pgdata"


async def list_clone_volumes() -> list[str]:
    """Имена томов по конвенции клон-нод (docker volume ls); docker недоступен —
    пусто (шаг пропускается, как и контейнерный шаг дозора). Отдельная функция —
    тесты подменяют её."""
    try:
        proc = await asyncio.create_subprocess_exec(
            "docker",
            "volume",
            "ls",
            "--format",
            "{{.Name}}",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        out, _ = await asyncio.wait_for(proc.communicate(), 30)
    except Exception:  # noqa: BLE001 — docker недоступен: клон-шаг пропускается
        return []
    names = [n.strip() for n in out.decode().splitlines() if n.strip()]
    return [n for n in names if _CLONE_VOLUME_RE.match(n)]


async def volume_created_at(name: str) -> dt.datetime | None:
    """Момент создания тома (docker volume inspect); не удалось — None
    (сомнительное: вопрос без возраста не формируется)."""
    try:
        proc = await asyncio.create_subprocess_exec(
            "docker",
            "volume",
            "inspect",
            "-f",
            "{{.CreatedAt}}",
            name,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        out, _ = await asyncio.wait_for(proc.communicate(), 30)
    except Exception:  # noqa: BLE001
        return None
    if proc.returncode != 0:
        return None
    try:
        return dt.datetime.fromisoformat(out.decode().strip().replace("Z", "+00:00"))
    except ValueError:
        return None


async def check_unregistered_clones(session: AsyncSession) -> dict:
    """Клон-шаг дозора (СТ FNR-20 4.2.1): тома по конвенции клон-нод без записи
    реестра старше порога qa.clone_orphan_grace_days (суток, по умолчанию 7) —
    уведомление владельцу (идемпотентное, снимается на чистом обходе).
    Автоудалений нет. «off»/«0»/«false» — проверка спит; защищённые имена —
    общий список дозора qa.orphan_protected_names."""
    grace_raw = (
        await session.execute(
            sa.text("SELECT value FROM app_setting WHERE key = 'qa.clone_orphan_grace_days'")
        )
    ).scalar_one_or_none()
    grace_text = (grace_raw or "7").strip().lower()
    if grace_text in ("off", "0", "false"):
        return {"clone_orphans": [], "clone_skipped": [], "disabled": True}
    try:
        grace_days = int(grace_text)
    except ValueError:
        grace_days = 7
    protected_raw = (
        await session.execute(
            sa.text("SELECT value FROM app_setting WHERE key = 'qa.orphan_protected_names'")
        )
    ).scalar_one_or_none()
    protected = [p.strip().lower() for p in (protected_raw or "fnr8,uatdb").split(",") if p.strip()]
    volumes = await list_clone_volumes()
    now = dt.datetime.now(dt.timezone.utc)
    orphans: list[dict] = []
    skipped: list[str] = []
    for vol in volumes:
        low = vol.lower()
        if any(p in low for p in protected):
            skipped.append(vol)
            continue
        project = vol[: -len(_CLONE_VOLUME_SUFFIX)] if low.endswith(_CLONE_VOLUME_SUFFIX) else vol
        registered = (
            await session.execute(
                sa.text("SELECT 1 FROM qa_resource WHERE ref = :a OR ref = :b LIMIT 1"),
                {"a": vol, "b": project},
            )
        ).scalar_one_or_none()
        if registered is not None:
            skipped.append(vol)
            continue
        created = await volume_created_at(vol)
        if created is None:
            skipped.append(vol)
            continue
        if created.tzinfo is None:
            created = created.replace(tzinfo=dt.timezone.utc)
        age_days = int((now - created).total_seconds() // 86400)
        if age_days > grace_days:
            orphans.append({"ref": vol, "project": project, "age_days": age_days})
        else:
            skipped.append(vol)
    if orphans:
        listing = ", ".join(f"{o['ref']} ({o['age_days']} сут)" for o in orphans)
        from usecase.journal.notifications import raise_event

        await raise_event(
            session,
            _CLONE_NOTIFY_CODE,
            _CLONE_NOTIFY_EVENT,
            "Дозор: незарегистрированные клон-ресурсы — "
            f"{listing}. Зарегистрируйте в реестре или снесите; автоматически не удаляются.",
            tech_detail=f"порог {grace_days} сут; тома: {', '.join(o['ref'] for o in orphans)}",
        )
    else:
        from usecase.journal.notifications import resolve

        await resolve(session, _CLONE_NOTIFY_CODE, [_CLONE_NOTIFY_EVENT])
    await session.commit()
    return {"clone_orphans": orphans, "clone_skipped": skipped}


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

    # 3) клон-шаг (СТ FNR-20 4.2.1): тома клон-нод без записи реестра старше
    # порога — уведомление владельцу; автоудалений нет, сомнительное — пропуск
    try:
        clone_step = await check_unregistered_clones(session)
        result["clone_orphans"] = clone_step.get("clone_orphans", [])
        result["clone_skipped"] = clone_step.get("clone_skipped", [])
        if clone_step.get("disabled"):
            result["clone_disabled"] = True
    except Exception:  # noqa: BLE001 — клон-шаг не топит дозор
        result["clone_orphans"] = "error"

    await session.execute(
        sa.text(
            "INSERT INTO app_setting (key, value) VALUES ('qa.orphan_sweep_last', :v) "
            "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value"
        ),
        {"v": today},
    )
    await session.commit()
    return result
