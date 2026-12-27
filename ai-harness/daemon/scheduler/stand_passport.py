"""Стенд по паспорту проверки проекта (СТ FNR-22 4.2.1 п. 3): подъём и
остановка — командами паспорта, адреса — из его шаблонов, блок контекста о
стенде собирается из паспорта, а не зашит под один проект.

Стенд регистрируется в реестре ресурсов как «stand:<код>» и снимается
командой stop паспорта, когда задача (или история) закрыта."""

from __future__ import annotations

import asyncio
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path

from infrastructure.passport import Passport, code_vars, render, stand_values

STAND_REF_PREFIX = "stand:"


@dataclass
class StandUp:
    ok: bool
    values: dict[str, str] = field(default_factory=dict)
    reason: str = ""


async def run_cmd(
    cmd: str, cwd: str | Path, timeout: int, env: dict[str, str] | None = None
) -> tuple[int, str]:
    shell = ["/bin/sh", "-c", cmd] if sys.platform != "win32" else ["cmd", "/c", cmd]
    try:
        proc = await asyncio.create_subprocess_exec(
            *shell,
            cwd=str(cwd),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            env={**os.environ, **(env or {})},
        )
    except OSError as err:
        return 1, f"не удалось запустить: {err}"
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        return 1, f"превышено время ({timeout} с)"
    return proc.returncode or 0, out.decode("utf-8", errors="replace")


def _http_ok(url: str) -> bool:
    import urllib.request

    try:
        with urllib.request.urlopen(url, timeout=5) as resp:  # noqa: S310 — адрес из паспорта
            return 200 <= resp.status < 400
    except Exception:  # noqa: BLE001 — любой отказ = «ещё не готов»
        return False


async def wait_health(url: str, deadline_s: float, interval: float = 3.0) -> bool:
    loop = asyncio.get_event_loop()
    end = loop.time() + deadline_s
    while True:
        if await asyncio.to_thread(_http_ok, url):
            return True
        if loop.time() >= end:
            return False
        await asyncio.sleep(interval)


async def bring_up(
    passport: Passport, root: str | Path, code: str, src: str | Path | None = None
) -> StandUp:
    """Подъём стенда командой start (идемпотентность — на стороне команды
    проекта) и ожидание готовности по health. Пустой health — без пробы.
    {cwd} в командах — копия проверяемого кода (src: для пакета истории — копия
    предварительного слияния или ветки истории); без src — основная копия.
    Команда исполняется из основной копии: там инфраструктура стенда."""
    vals = code_vars(code, str(src or root))
    rc, out = await run_cmd(render(passport.start, vals), root, passport.start_timeout_sec)
    if rc != 0:
        return StandUp(False, vals, f"подъём стенда не удался: {out.strip()[-240:]}")
    vals = stand_values(passport, root, code)
    if src:
        vals["cwd"] = str(src)
    health = render(passport.health, vals)
    if health:
        if "{" in health:
            return StandUp(False, vals, f"адрес готовности не разрешён: {health}")
        if not await wait_health(health, passport.start_timeout_sec):
            return StandUp(False, vals, f"стенд поднят, но не ответил на {health}")
    return StandUp(True, vals)


async def stop_stand(passport: Passport, root: str | Path, code: str) -> tuple[int, str]:
    return await run_cmd(render(passport.stop, code_vars(code, str(root))), root, 300)


def stand_check_env(passport: Passport, values: dict[str, str], secret: str | None) -> dict:
    """Переменные окружения проверок, которые демон исполняет на стенде."""
    env = {"HARNESS_STAND_CODE": values.get("code", "")}
    if values.get("web"):
        env["HARNESS_STAND_WEB"] = values["web"]
    if values.get("api"):
        env["HARNESS_STAND_API"] = values["api"]
    if passport.auth_mode != "none":
        env["HARNESS_STAND_AUTH_MODE"] = passport.auth_mode
        if secret:
            env["HARNESS_STAND_AUTH"] = secret
    return env


def stand_block(passport: Passport, values: dict[str, str], code: str) -> str:
    """Секция контекста «Стенд задачи», собранная из паспорта (п. 3)."""
    lines = ["\n## Стенд задачи (поднят демоном по паспорту проверки проекта)"]
    if values.get("web"):
        lines.append(f"- веб-интерфейс стенда: {values['web']}")
    if values.get("api"):
        lines.append(f"- API стенда: {values['api']}")
    if passport.auth_mode == "none":
        lines.append("- вход: не требуется")
    else:
        lines.append(
            f"- вход: {passport.auth_mode}; учётные данные — в настройке конвейера "
            f"«{passport.auth_secret_key}» (демон передаёт их своим проверкам)"
        )
    if passport.seed:
        lines.append(f"- тестовые данные: `{render(passport.seed, values)}`")
    rebuild = f"{render(passport.stop, values)} && {render(passport.start, values)}"
    lines.append(f"- пересобрать стенд: `{rebuild}`")
    lines += [f"- {render(n, values)}" for n in passport.notes]
    lines.append("- уборку стенда делает демон после закрытия задачи")
    return "\n".join(lines)
