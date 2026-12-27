"""Жизненный цикл QA-песочницы силами демона (FNR-21 FR-5.3).

До старта прогона на in_testing демон сам поднимает пробную среду —
клон (история о конвейере, СТ FNR-20) или песок (задача с тегом needs_e2e,
СТ FNR-18) — регистрирует её в реестре qa_resource и отдаёт агенту готовые
адреса в контексте. Уборка наследуется: тиковый реапер закрытых прогонов
(usecase.qa.cleanup) гасит зарегистрированные стеки и базы по run_id.
Сбой подъёма прогон не роняет — в контексте просто нет секции среды, и
тестировщик поднимает среду сам по прежнему канону скилла."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

_LIFECYCLE_TAGS = ("needs_e2e", "e2e")  # канон стенда — «e2e»
_ENV_KEYS = ("COMPOSE_PROJECT_NAME", "POSTGRES_DB", "AH_BACKEND_PORT", "AH_FRONTEND_PORT")
_HOSTS = ("host.docker.internal", "127.0.0.1")


def parse_env_ports(text: str) -> dict:
    """Порты/имена из профиля песка/клона (ai-harness/.env.sandbox|.env.clone.<КОД>)."""
    out: dict = {}
    for line in (text or "").splitlines():
        key, _, val = line.partition("=")
        key = key.strip()
        if key in _ENV_KEYS and val.strip():
            out[key] = val.strip()
    return out


def qa_env_block(env: dict) -> str:
    """Секция контекста «Готовая среда пробы»: адреса уже подняты демоном."""
    port_be = env.get("AH_BACKEND_PORT") or ""
    port_fe = env.get("AH_FRONTEND_PORT") or ""
    lines = [
        "\n## Готовая среда пробы (поднята демоном ДО прогона — FR-5.3)",
        f"- режим: {env.get('mode')}; compose-проект: {env.get('project')}",
    ]
    if port_be:
        lines.append(
            f"- backend: http://127.0.0.1:{port_be} (из контейнера — host.docker.internal "
            "того же порта)"
        )
    if port_fe:
        lines.append(f"- frontend: http://127.0.0.1:{port_fe}")
    if env.get("POSTGRES_DB"):
        lines.append(f"- база пробы: {env['POSTGRES_DB']} (поднимать/сносить её не нужно)")
    if env.get("mode") == "clone":
        lines += [
            "- клон-демон стартовал НА ПАУЗЕ: распауза — осознанный шаг с предусловием "
            "(сначала останови незавершённые прогоны клона штатной остановкой), причина — в отчёт",
            "- работаешь ТОЛЬКО по адресам клона; живому стеку — ни одной команды на мутацию",
        ]
    lines.append(
        "- среда зарегистрирована в реестре ресурсов: уборку после прогона делает демон; "
        "сам не сноси. Если секции среды в контексте НЕт — среда не поднялась: подними сам "
        "по канону скилла (scripts/sandbox.sh) и зарегистрируй resource_register'ом"
    )
    return "\n".join(lines)


async def wait_ports_open(
    hosts: tuple[str, ...], ports: tuple[int, ...], deadline_s: float
) -> bool:
    """Все порты отвечают на TCP хотя бы с одного хоста за отведённое время."""
    loop = asyncio.get_event_loop()
    end = loop.time() + deadline_s
    while True:
        for host in hosts:
            ok = True
            for port in ports:
                try:
                    _, writer = await asyncio.wait_for(
                        asyncio.open_connection(host, port), timeout=3
                    )
                    writer.close()
                except (OSError, asyncio.TimeoutError):
                    ok = False
                    break
            if ok:
                return True
        if loop.time() >= end:
            return False
        await asyncio.sleep(3)


_STAND_TAGS = ("ui", "backend", "needs_e2e", "e2e")
_STAND_KINDS = ("work", "review", "acceptance")


class QaLifecycleMixin:
    # --- стенд задачи (25.12.2026): до прогона ui/backend-задачи ------------

    async def _ensure_task_stand(self, session: AsyncSession, task, cwd: str | None) -> str | None:
        """Стенд задачи поднимается один раз (идемпотентно) до прогона этапов
        работа/ревью/приёмка у задач с тегами ui|backend|needs_e2e. Сбой подъёма
        прогон не роняет: секции нет — агент работает без стенда."""
        from domain.flow.behaviors import status_def

        sdef = await status_def(session, task)
        if sdef is None or sdef.kind not in _STAND_KINDS:
            return None
        type_key = (
            await session.execute(
                sa.text("SELECT key FROM task_type WHERE id = :t"), {"t": str(task.task_type_id)}
            )
        ).scalar_one_or_none()
        if type_key == "story":
            return None
        tagged = (
            await session.execute(
                sa.text(
                    "SELECT count(*) FROM task_tag tt JOIN tag tg ON tg.id = tt.tag_id "
                    "WHERE tt.task_id = :t AND tg.label = ANY(:lbl)"
                ),
                {"t": str(task.id), "lbl": list(_STAND_TAGS)},
            )
        ).scalar_one()
        if not tagged:
            return None
        return await self._passport_stand(session, task, cwd, task.code)

    async def _passport_stand(self, session: AsyncSession, task, root: str | None, code: str):
        """Стенд по паспорту проверки проекта (FNR-22 4.2.1 п. 3): команды и
        адреса — из паспорта основной копии; нет паспорта — стенда нет (проверки
        e2e/visual/story получат неизвестность «нет паспорта проверки проекта»).
        Возвращает секцию контекста или None; транзакция закрыта до подъёма."""
        from infrastructure.passport import PassportError, load_passport

        from daemon.scheduler.stand_passport import STAND_REF_PREFIX, bring_up, run_cmd, stand_block

        try:
            passport = load_passport(root)
        except PassportError as err:
            await self._chronicle_lifecycle_note(session, task, f"Стенд не поднят: {err}")
            return None
        if passport is None:
            return None
        await session.commit()
        up = await bring_up(passport, root or ".", code)
        if not up.ok:
            await self._chronicle_lifecycle_note(
                session, task, f"Стенд задачи не поднялся — агент работает без него: {up.reason}"
            )
            return None
        inserted = (
            await session.execute(
                sa.text(
                    "INSERT INTO qa_resource (id, run_id, task_id, kind, ref, note) "
                    "VALUES (gen_random_uuid(), NULL, :t, 'stack', :ref, :n) "
                    "ON CONFLICT (kind, ref) DO UPDATE SET task_id = :t, note = :n, "
                    "reaped_at = NULL, reaped_by = NULL RETURNING (xmax = 0)"
                ),
                {
                    "t": str(task.id),
                    "ref": f"{STAND_REF_PREFIX}{code}",
                    "n": "стенд по паспорту: живёт до закрытия задачи",
                },
            )
        ).scalar_one()
        await session.commit()
        if inserted and passport.seed:
            from infrastructure.passport import render

            rc, out = await run_cmd(render(passport.seed, up.values), root or ".", 900)
            if rc != 0:
                await self._chronicle_lifecycle_note(
                    session, task, f"Тестовые данные стенда не загружены: {out.strip()[-240:]}"
                )
        return stand_block(passport, up.values, code)

    async def _reap_closed_task_stands(self, session: AsyncSession) -> int:
        """Стенды закрытых задач (done/canceled/zaversheno) сносятся демоном."""
        # стенд — compose-проект «harness-<код>-stand»; уборка по реестру, не по
        # шаблону имён: незарегистрированное демон не трогает
        # FNR-22 4.2.1: стенды по паспорту — «stand:<код>», снимаются командой
        # stop паспорта основной копии проекта задачи
        rows = (
            await session.execute(
                sa.text(
                    "SELECT qr.id, qr.ref, t.code, p.path, t.repo_path FROM qa_resource qr "
                    "JOIN task t ON t.id = qr.task_id JOIN project p ON p.id = t.project_id "
                    "WHERE qr.reaped_at IS NULL AND qr.kind = 'stack' "
                    "AND (qr.ref LIKE 'harness-%-stand' OR qr.ref LIKE 'stand:%') "
                    "AND t.status_key IN ('done', 'canceled', 'zaversheno', 'completed')"
                )
            )
        ).all()
        reaped = 0
        for rid, ref, _code, ppath, repo_path in rows:
            if ref.startswith("stand:"):
                rc = await self._passport_stop(ppath, repo_path, ref[len("stand:") :])
            else:
                rc = await self._compose_down(ref)
            if rc == 0:
                await session.execute(
                    sa.text(
                        "UPDATE qa_resource SET reaped_at = now(), reaped_by = 'run_close', "
                        "note = 'стенд снят: задача закрыта' WHERE id = :i"
                    ),
                    {"i": str(rid)},
                )
                reaped += 1
        if reaped:
            await session.commit()
        return reaped

    async def _compose_down(self, ref: str) -> int:
        proc = await asyncio.create_subprocess_exec(
            "docker",
            "compose",
            "-p",
            ref,
            "down",
            "-v",
            "--remove-orphans",
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            await asyncio.wait_for(proc.wait(), timeout=120)
        except asyncio.TimeoutError:
            proc.kill()
            return 1
        return proc.returncode or 0

    async def _passport_stop(self, project_path: str | None, repo_path: str | None, code: str):
        from infrastructure.passport import PassportError, load_passport
        from infrastructure.paths import host_to_container, task_repo_root

        from daemon.scheduler.stand_passport import stop_stand

        if not project_path:
            return 1
        root = host_to_container(task_repo_root(project_path, repo_path))
        try:
            passport = load_passport(root)
        except PassportError:
            return 1
        if passport is None:
            return 1
        rc, _out = await stop_stand(passport, root, code)
        return rc

    # --- FR-5.3: пробная среда до прогона тестировщика ----------------------

    async def _qa_lifecycle_mode(
        self, session: AsyncSession, task, cfg: dict[str, str]
    ) -> dict | None:
        """Решение о среде: клон для истории на in_testing, песок для задачи
        с тегом needs_e2e. Только чтение — долгие операции отдельно."""
        if str(cfg.get("daemon.qa_lifecycle_enabled") or "true").strip().lower() in (
            "0",
            "false",
            "no",
            "off",
        ):
            return None
        # семантика в данные (ФНР-16): этап приёмки по kind статуса, не литерал
        from domain.flow.behaviors import status_def

        sdef = await status_def(session, task)
        if sdef is None or sdef.kind != "acceptance":
            return None
        type_key = (
            await session.execute(
                sa.text("SELECT key FROM task_type WHERE id = :t"),
                {"t": str(task.task_type_id)},
            )
        ).scalar_one_or_none()
        if type_key is None:
            return None
        if type_key == "story":
            return {"mode": "clone", "project": f"harness-clone-{task.code.lower()}"}
        tagged = (
            await session.execute(
                sa.text(
                    "SELECT count(*) FROM task_tag tt JOIN tag tg ON tg.id = tt.tag_id "
                    "WHERE tt.task_id = :t AND tg.label = ANY(:lbl)"
                ),
                {"t": str(task.id), "lbl": list(_LIFECYCLE_TAGS)},
            )
        ).scalar_one()
        if tagged:
            return {
                "mode": "sandbox",
                "project": f"harness-sbx-{task.code.lower()}",
            }
        return None

    async def _run_sandbox_script(
        self, args: list[str], cwd: str | None, project: str | None = None
    ) -> tuple[int, str]:
        """scripts/sandbox.sh … из каталога прогона; stdout — для диагностики.
        Для песка проект переопределяется на уникальный (параллельные пробы)."""
        script = Path(cwd or ".") / "scripts" / "sandbox.sh"
        if not script.is_file():
            return 1, f"нет {script}"
        env = dict(os.environ)
        if project:
            env["HARNESS_SANDBOX_PROJECT"] = project
        proc = await asyncio.create_subprocess_exec(
            "bash",
            str(script),
            *args,
            cwd=str(cwd) if cwd else ".",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            env=env,
        )
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), timeout=900)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            return 1, "таймаут подъёма среды (900 с)"
        return proc.returncode, out.decode(errors="replace")

    def _read_env_profile(self, cwd: str | None, mode: str, code: str) -> dict:
        base = Path(cwd or ".") / "ai-harness"
        name = f".env.clone.{code.lower()}" if mode == "clone" else ".env.sandbox"
        path = base / name
        if not path.is_file():
            return {}
        try:
            return parse_env_ports(path.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            return {}

    async def _chronicle_lifecycle_note(self, session: AsyncSession, task, message: str) -> None:
        from daemon.scheduler.helpers import _chronicle

        session.add(_chronicle(task.id, "QA_LIFECYCLE", message[:500]))
        await session.commit()

    async def _ensure_qa_environment(
        self,
        session: AsyncSession,
        task,
        run_id: str | None,
        cfg: dict[str, str],
        cwd: str | None,
    ) -> str | None:
        """Подъём среды до прогона: транзакция закрывается перед долгим скриптом
        (idle-in-transaction 29.10), ресурсы — в реестр с привязкой к run_id.
        Возвращает секцию контекста или None (не нужен/не поднялся)."""
        mode_info = await self._qa_lifecycle_mode(session, task, cfg)
        if mode_info is None:
            return None
        mode = mode_info["mode"]
        project = mode_info["project"]
        await session.commit()  # транзакция не должна переживать 1–5 мин подъёма
        args = ["clone", "up", task.code] if mode == "clone" else ["up"]
        rc, out = await self._run_sandbox_script(args, cwd, project if mode == "sandbox" else None)
        if rc != 0:
            await self._chronicle_lifecycle_note(
                session,
                task,
                f"FR-5.3: среда ({mode}) не поднялась — агент поднимет сам: {out.strip()[-280:]}",
            )
            return None
        env = self._read_env_profile(cwd, mode, task.code.lower())
        env["mode"] = mode
        env["project"] = env.get("COMPOSE_PROJECT_NAME") or project
        ports = tuple(int(env[k]) for k in ("AH_BACKEND_PORT", "AH_FRONTEND_PORT") if env.get(k))
        if not ports or not await wait_ports_open(_HOSTS, ports, 120 if mode == "sandbox" else 240):
            await self._chronicle_lifecycle_note(
                session,
                task,
                f"FR-5.3: среда ({mode}) поднята, но порты не открылись — агент "
                "проверит и поднимет сам при нужде",
            )
            return None
        db_name = env.get("POSTGRES_DB") or ""
        resources = [("stack", str(env["project"]))]
        if db_name:
            resources.append(("database", db_name))
        for kind, ref in resources:
            await session.execute(
                sa.text(
                    "INSERT INTO qa_resource (id, run_id, task_id, kind, ref, note) "
                    "VALUES (gen_random_uuid(), :r, :t, :k, :ref, :n) "
                    "ON CONFLICT (kind, ref) DO UPDATE SET run_id = :r, task_id = :t, "
                    "note = :n, reaped_at = NULL, reaped_by = NULL, registered_at = now()"
                ),
                {
                    "r": run_id,
                    "t": str(task.id),
                    "k": kind,
                    "ref": ref,
                    "n": "поднят демоном до прогона (FNR-21 FR-5.3)",
                },
            )
        await session.commit()
        return qa_env_block(env)
