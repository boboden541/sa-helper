"""Точка входа демона: python -m daemon.main (переиспользует домен backend'а)."""

from __future__ import annotations

import asyncio
import logging

from database import get_sessionmaker

from daemon.scheduler.scheduler import Daemon

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")


async def _listen_wakeup(event: asyncio.Event) -> None:
    """Фоновый подписчик Postgres LISTEN harness_wakeup (FNR-21 FR-9.2).
    При разрыве соединения тихо переподключается — цикл тиков продолжает жить."""
    import os

    import asyncpg
    from infrastructure.wakeup import WAKEUP_CHANNEL

    dsn = (os.getenv("DATABASE_URL") or "").replace("+asyncpg", "")
    if not dsn:
        return
    while True:
        conn = None
        try:
            conn = await asyncpg.connect(dsn)
            await conn.add_listener(WAKEUP_CHANNEL, lambda *_a: event.set())
            logging.info("демон подписан на канал пробуждения %s", WAKEUP_CHANNEL)
            while not conn.is_closed():
                await asyncio.sleep(30)
        except asyncio.CancelledError:
            raise
        except Exception as err:  # noqa: BLE001 — fail-open
            logging.debug("wakeup-listener переподключение: %s", err)
            await asyncio.sleep(5)
        finally:
            if conn is not None and not conn.is_closed():
                try:
                    await conn.close()
                except Exception:  # noqa: BLE001
                    pass


async def _sleep_or_wakeup(seconds: int, wakeup: asyncio.Event) -> None:
    wakeup.clear()
    try:
        await asyncio.wait_for(wakeup.wait(), timeout=seconds)
    except asyncio.TimeoutError:
        pass


async def main() -> None:
    import os

    from daemon.runner.agent_runner import ClaudeCodeRunner

    if os.getenv("DAEMON_DEMO") == "1":
        # Демо-режим: показательная лента событий для панели «Прогоны» без SDK
        from daemon.runner.agent_runner import FakeRunner

        logging.warning("DAEMON_DEMO=1 — агент работает в демонстрационном режиме")
        runner = FakeRunner()
    elif os.getenv("DAEMON_FAKE_RUNNER") == "1":
        # Профиль песка (FNR_18 4.3.2): пробы конвейера на fake-агентах —
        # контракт отчёта совпадает с реальным раннером, провайдер не нужен,
        # токены не расходуются. Только песочный демон: живой демон этим
        # переключателем не управляется (env песка изолирован проектом compose)
        from daemon.runner.agent_runner import FakeRunner

        logging.warning("DAEMON_FAKE_RUNNER=1 — демон песка: fake-агенты (пробы без провайдера)")
        runner = FakeRunner()
    else:
        try:
            runner = ClaudeCodeRunner()
        except RuntimeError:
            logging.warning(
                "claude-agent-sdk не установлен — демон работает в режиме без запуска агентов"
            )
            from daemon.runner.agent_runner import FakeRunner

            runner = FakeRunner(
                script=lambda req: __import__(
                    "daemon.runner.agent_runner", fromlist=["RunReport"]
                ).RunReport(
                    status="blocked",
                    summary_md="раннер агентов не настроен (claude-agent-sdk не установлен) — "
                    "требуется участие человека",
                )
            )

    daemon = Daemon(get_sessionmaker(), runner)
    wakeup = asyncio.Event()
    listener_task = asyncio.create_task(_listen_wakeup(wakeup))
    # стартовый интервал — из окружения; дальше источник истины —
    # app_setting daemon.tick_seconds, перечитывается перед каждым сном
    tick_seconds = max(1, int(os.getenv("DAEMON_TICK_SECONDS", "5")))
    logging.info("демон запущен (тик %s с)", tick_seconds)
    try:
        while True:
            import time as _time

            started = _time.monotonic()
            try:
                summary = await daemon.tick()
                duration = _time.monotonic() - started
                if duration > 10:
                    logging.warning("медленный тик: %.1f с — %s", duration, summary)
                elif any(v for k, v in summary.items() if k != "launched") or summary["launched"]:
                    logging.info("тик: %s", summary)
            except Exception:  # noqa: BLE001
                logging.exception("ошибка тика")
            tick_seconds = await daemon.tick_seconds(tick_seconds)
            await _sleep_or_wakeup(tick_seconds, wakeup)
    finally:
        listener_task.cancel()


if __name__ == "__main__":
    asyncio.run(main())
