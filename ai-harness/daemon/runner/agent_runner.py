"""Контракт раннера агента (риск R7, СТ §4.3.1 + решение владельца: Claude Agent SDK).

Вход: скилл + контекст задачи + worktree. Выход: RunReport (статус, summary,
обновления чеклистов, артефакт, предложенный переход). Heartbeat и прерывание —
зона ответственности scheduler (_touch_active/_sweep_dead_runs) и
reservation.release_reservation.

Живой лог (решение владельца 26.10.2026): раннер отдаёт каждое событие SDK
через req.on_event(kind, text=None, data=None) — промт, размышления,
вызовы инструментов, результаты, отчёт. Панель «вкладка Агент» стримит их
в реальном времени; демон пишет строки в task_run_log.

Токены (решение владельца 27.10.2026): usage каждого хода SDK накапливается
и отдаётся событием req.emit("usage", data={input, output, cache}) —
накопительные абсолютные значения за прогон; демон пишет их в task_run,
а интерфейс показывает живой счётчик (например «1300К»).
"""

from __future__ import annotations

import asyncio
import dataclasses
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path

from daemon.runner.harness_tools import COMMAND_POLICY_NOTE, attach_harness, harness_tools_note
from daemon.runner.migration_tools import apply_migration_outcome
from daemon.runner.tools_link import (
    _link_agent_dir,
    link_tools_for_cwd,
    unlink_tools_for_cwd,
)

EventFn = Callable[..., Awaitable[None]]

# Старый SDK без поля env у опций: ANTHROPIC_* ставятся в os.environ всего
# процесса — два параллельных прогона с разными подключениями могли уйти
# с чужим токеном/моделью. Такие прогоны сериализуются локом; современный
# путь (options.env) работает без локи — параллелизм сохраняется.
_ENV_LOCK = asyncio.Lock()

# лимит SDK на вызов MCP-инструмента при ожидании человека: МИЛЛИСЕКУНДЫ (CLI
# парсит «2h» как число); 1 час покрывает daemon.question_wait_minutes с запасом
ASK_TOOL_TIMEOUT = "3600000"


@dataclass
class RunRequest:
    task_code: str
    context_md: str
    persona: str | None = None  # «Имя — роль»: единственная персона-строка от агента
    worktree_path: Path | None = None
    # cwd прогона без worktree (папка проекта); при worktree cwd = worktree_path
    cwd_path: str | None = None
    provider: dict | None = None  # {protocol,url,model,token} расшифрован только здесь
    timeouts: dict = field(default_factory=lambda: {"start": 300, "work": 1800})
    allowed_tools: tuple[str, ...] = ("Read", "Grep", "Glob", "Edit", "Write", "Bash", "Skill")
    model: str | None = None  # модель прогона (иначе модель подключения)
    mcp_servers: dict | None = None  # {имя: {url|command, …}} — MCP-серверы
    agent_dir: str | None = None  # папка агентов (.claude); путь уже в координатах контейнера
    skills_md: tuple[str, ...] = ()  # содержимое явно назначенных скиллов (реестр инструментов)
    skills: tuple[str, ...] = ()  # имена скиллов; первый — вызовом /имя первой строкой промта
    max_turns: int = 100  # ходов SDK; демон всегда передаёт app_setting daemon.max_turns
    resume_session_id: str | None = None  # продолжить прошлую сессию (лимит ходов/таймаут)
    soft_turns: int | None = None  # мягкий лимит ходов: смена сессии до деградации контекста
    on_event: EventFn | None = None  # async (kind, text=None, data=None)
    # инструменты прогона «harness» (in-process MCP) и политика команд (0021):
    # ask_person(question, choices) -> dict, self_check() -> dict,
    # command_ask(command) -> dict; None — инструмент недоступен в этом прогоне
    ask_person: Callable[..., Awaitable[dict]] | None = None
    self_check: Callable[[], Awaitable[dict]] | None = None
    # создание подзадач истории ПО ХОДУ РАБОТЫ (AH-196): create_tasks(tasks) ->
    # {created: [{code, title}], skipped: [title], failed: [причина]}; None —
    # инструмент недоступен. Та же доменная логика, что у блока tasks_create
    # отчёта (AH-195): идемпотентность по title — общий хелпер с ним
    create_tasks: Callable[..., Awaitable[dict]] | None = None
    # регистрация ресурса пробы ПО ХОДУ РАБОТЫ (FNR_18 4.2.2): resource_register(
    # kind, ref, note) -> {ok, id, updated}; None — недоступен. Пишет в
    # qa_resource: перечень созданного переживает смерть сессии, уборка (4.2.3)
    # и дозор (4.2.4) работают по реестру
    resource_register: Callable[..., Awaitable[dict]] | None = None
    command_policy: dict | None = None
    command_ask: Callable[[str], Awaitable[dict]] | None = None
    # канал доставки команды остановки (СТ §4.3.2, AH-287): опрос отметки
    # stop_requested() -> bool (SELECT по PK на каждый вызов инструмента) и
    # факты stop_facts() -> dict; None — канал не подключён (легаси-вызовы,
    # тесты) — по образцу ask_person/command_ask
    stop_requested: Callable[[], Awaitable[bool]] | None = None
    stop_facts: Callable[[], Awaitable[dict]] | None = None
    # общее состояние канала остановки: пишут хуки (stop_hook/bash_hook),
    # guard bash_hook не зависит от порядка вызова хуков SDK
    stop_state: dict = field(default_factory=lambda: {"active": False, "instruction": None})
    # состояние счётчика ходов для turn_guard-хука (ведёт раннер, читает хук)
    turn_state: dict = field(default_factory=lambda: {"turns": 0, "warned": False})
    # FNR-21 FR-4.2/FR-6.1: id прогона и потолок одной Bash-команды (секунды)
    run_id: str | None = None
    command_timeout_seconds: int | None = None
    # FNR-21 FR-2: короткий дельта-промт при --resume (при потере сессии
    # происходит прозрачный фолбэк на свежий запуск с полным _build_prompt)
    resume_prompt: str | None = None
    # FNR-21 FR-1.3 + FR-3.2: живой чеклист и структурированная сдача отчёта
    checklist_sync: Callable[..., Awaitable[dict]] | None = None
    validate_report: Callable[[dict], Awaitable[dict]] | None = None
    submitted_report: RunReport | None = None
    # FNR-21 FR-8.1: обрезка вывода инструментов (spill-to-file)
    outputs_dir: str | None = None  # каталог spill-файлов, координаты контейнера
    outputs_agent_root: str | None = None  # корень проекта для подсказки агенту
    outputs_root_host: str | None = None  # корень проекта как на хосте (путь в БД)
    tool_output_max_chars: int = 0  # Bash/MCP; 0 — обрезка выключена
    read_output_max_chars: int = 0  # Read
    read_full_max_lines: int = 0  # Read целиком длиннее — отказ с картой (0 — выкл)
    # метаданные обрезки {tool_use_id: {...}} — подхватывает запись tool_result
    truncation_meta: dict = field(default_factory=dict)
    # FNR-21 FR-6.2/6.3: watermark-миграция контекста и капсула передачи
    usage_snapshot: Callable[[], Awaitable[dict | None]] | None = None
    # FR-6.2 красный порог: штатный стоп-кран (stop_requested_at) — прогон
    # закрывается механизмом остановки с запасной капсулой, без deny-петли
    request_stop: Callable[[], Awaitable[None]] | None = None
    save_handoff: Callable[[dict], Awaitable[dict]] | None = None
    # ПСИ регистрирует ИИ (решение владельца 22.12): register_psi(sections,
    # preamble_md) -> {version}; доверенный колбэк домена, без HTTP на :8000
    register_psi: Callable[..., Awaitable[dict]] | None = None
    # пороги {handoff, hard, grace, max_run_tokens, max_task_tokens}; пусто — выключено
    watermark: dict = field(default_factory=dict)
    # тексты отказов submit_report (предохранитель AH-374): та же ошибка дважды —
    # резервный JSON-канал вместо кругов формы
    submit_errors: list[str] = field(default_factory=list)

    async def emit(self, kind: str, text: str | None = None, data: dict | None = None) -> None:
        if self.on_event is None:
            return
        try:
            await self.on_event(kind, text=text, data=data)
        except Exception as err:  # noqa: BLE001 — лог не должен ронять прогон
            import logging

            logging.getLogger("daemon").warning("on_event failed (%s): %r", kind, err)


def _build_prompt(req: RunRequest) -> str:
    """Промт прогона: персона + вызов скилла + контекст задачи + контракт отчёта.

    Скилл-первый запуск (решение владельца 09.11.2026): сессия начинается
    явным вызовом /имя-скилла — методология активируется командой, а не
    подкладывается пассивным текстом (пассивный текст модель вольна
    недоиспользовать). Первый скилл из списка — вызовом, остальные —
    приложенным текстом. Персона — только имя агента."""
    parts = [f"Ты — {req.persona or 'исполнитель этапа конвейера'}."]
    if req.skills:
        parts.append(f"/{req.skills[0]}")
    parts.append(f"# Контекст задачи\n{req.context_md}")
    if req.skills:
        secondary = req.skills_md[1:]
        if secondary:
            # Оптимизация 22.12 (FNR-21): вторичные скиллы НЕ вставляются
            # текстом — они доступны нативно через Skill-инструмент (агент_dir
            # смонтирован, CLI видит .claude/skills); в промт — только имена.
            # Инцидент 21–22.12: 29 сессий × 10–15 КБ тел скиллов, перечитанных
            # каждым ходом. Полные тела — легаси-фолбэк ниже.
            names = ", ".join(req.skills[1:])
            parts.append(
                "# Дополнительные скиллы: доступны нативно через Skill-инструмент "
                f"({names}) — вызывай по мере надобности, тексты не приложены."
            )
    elif req.skills_md:
        parts.append("# Подключённые скиллы (реестр инструментов)\n" + "\n\n".join(req.skills_md))
    parts.append(REPORT_CONTRACT_BRIEF)
    note = harness_tools_note(req)
    if note:
        parts.append(note)
    if req.command_policy and req.command_policy.get("mode") != "off":
        parts.append(COMMAND_POLICY_NOTE)
    return "\n\n".join(parts)


def _options_cls(sdk) -> type:
    """Класс опций: в SDK 0.2+ это ClaudeAgentOptions, в старых версиях — ClaudeCodeOptions."""
    cls = getattr(sdk, "ClaudeAgentOptions", None) or getattr(sdk, "ClaudeCodeOptions", None)
    if cls is None:
        raise RuntimeError(
            "claude-agent-sdk: не найден класс опций (ClaudeAgentOptions/ClaudeCodeOptions)"
        )
    return cls


def _options_kwargs(req: RunRequest, fields: set[str]) -> dict:
    """Опции вызова SDK — только те, что поддерживаются данной версией пакета.

    Неизвестные данной версии опции тихо отбрасываются: старый SDK не падает
    от новых полей профиля агента."""
    kwargs: dict = {
        "cwd": str(req.cwd_path or req.worktree_path or ""),
        "allowed_tools": list(req.allowed_tools),
        "permission_mode": "acceptEdits",
        "max_turns": int(getattr(req, "max_turns", 100) or 100),
    }
    if req.model:
        kwargs["model"] = req.model
    if req.mcp_servers:
        kwargs["mcp_servers"] = req.mcp_servers
    if req.agent_dir:
        # подхват .claude из worktree: скиллы, команды, субагенты, настройки
        kwargs["setting_sources"] = ["project"]
    if getattr(req, "resume_session_id", None):
        # продолжение оборванной сессии (лимит ходов/таймаут); старый SDK без
        # поля resume тихо отбросит опцию и начнёт свежую сессию
        kwargs["resume"] = req.resume_session_id
    return {k: v for k, v in kwargs.items() if k in fields}


def _sdk_env(
    provider: dict | None,
    *,
    command_timeout_seconds: int | None = None,
    run_id: str | None = None,
) -> dict[str, str]:
    """ANTHROPIC_* из расшифрованного подключения.

    openai — через мост LiteLLM и прокси учёта backend'а `/v1/*`;
    anthropic — через прокси учёта `/v1/anthropic/<conn_id>` (когда включён
    proxy_anthropic, FNR-21 FR-6.1) либо напрямую (тесты / без connection_id).
    FNR-21 FR-7: ANTHROPIC_DEFAULT_HAIKU_MODEL получает отдельную `fast_model`
    (или `bridge_fast_model`), а не перетирается тяжёлой основной моделью."""
    import os

    # фоновая команда будит ход после закрытия канала хуков: «closed its
    # connection» на всех инструментах, включая submit_report (16M, 26.12.2026)
    env: dict[str, str] = {"CLAUDE_CODE_DISABLE_BACKGROUND_TASKS": "1"}
    if command_timeout_seconds and command_timeout_seconds > 0:
        ms = str(int(command_timeout_seconds) * 1000)
        env["BASH_DEFAULT_TIMEOUT_MS"] = ms
        env["BASH_MAX_TIMEOUT_MS"] = ms
    if not provider:
        return env

    if provider.get("protocol") == "openai":
        model = provider.get("bridge_model") or provider.get("model") or ""
        fast = provider.get("bridge_fast_model") or model
        base = os.getenv("BRIDGE_PROXY_URL", "http://backend:8000")
        env.update(
            {
                "ANTHROPIC_BASE_URL": base,
                "ANTHROPIC_AUTH_TOKEN": os.getenv("LITELLM_MASTER_KEY", "sk-harness-bridge"),
                "ANTHROPIC_MODEL": model,
                "ANTHROPIC_DEFAULT_HAIKU_MODEL": fast,
            }
        )
        if run_id:
            env["ANTHROPIC_CUSTOM_HEADERS"] = f"x-harness-run-id: {run_id}"
        return env
    if provider.get("protocol") not in (None, "anthropic"):
        return env
    use_proxy = (
        bool(provider.get("proxy_anthropic"))
        and bool(provider.get("connection_id"))
        and os.getenv("BRIDGE_PROXY_ANTHROPIC", "1") != "0"
    )
    if use_proxy:
        base = os.getenv("BRIDGE_PROXY_URL", "http://backend:8000").rstrip("/")
        env["ANTHROPIC_BASE_URL"] = f"{base}/v1/anthropic/{provider['connection_id']}"
        env["ANTHROPIC_AUTH_TOKEN"] = os.getenv("LITELLM_MASTER_KEY", "sk-harness-bridge")
        if run_id:
            env["ANTHROPIC_CUSTOM_HEADERS"] = f"x-harness-run-id: {run_id}"
    else:
        if provider.get("token"):
            env["ANTHROPIC_AUTH_TOKEN"] = provider["token"]
        if provider.get("url"):
            env["ANTHROPIC_BASE_URL"] = provider["url"]
    if provider.get("model"):
        env["ANTHROPIC_MODEL"] = provider["model"]
        env["ANTHROPIC_DEFAULT_HAIKU_MODEL"] = provider.get("fast_model") or provider["model"]
    return env


class RunnerTimeout(Exception):
    """SDK/process did not produce messages within configured timeouts."""


class RunnerSoftLimit(Exception):
    """Сессия достигла мягкого лимита ходов: контекст вырос, продуктивность
    хода падает — завершаем и продолжаем в СВЕЖЕЙ сессии (handoff из лога)."""


class ClaudeCodeRunner:
    """Реальный раннер: headless Claude Agent SDK в worktree задачи.

    Каждое сообщение SDK превращается в событие req.on_event:
    system (старт сессии) → thinking (текст/размышления ассистента, целиком)
    → tool (вызов) → tool_result (хвост результата) → report (итог).
    """

    # умеет доставлять отказ на вызов инструмента (СТ §4.3.2.2 п.2): хуки
    # PreToolUse крепятся в attach_harness. Имя флага закреплено планом AH-286 —
    # их тик читает getattr(runner, "can_deliver_stop", False); не переименовывать
    can_deliver_stop = True

    def __init__(self, sdk_module=None) -> None:
        if sdk_module is not None:
            self._sdk = sdk_module  # подменный SDK для тестов
            return
        try:
            import claude_agent_sdk as sdk  # noqa: F401

            self._sdk = sdk
        except ImportError as err:  # pragma: no cover
            raise RuntimeError(
                "claude-agent-sdk не установлен: pip install 'ai-harness[daemon]'"
                " (и CLI Claude Code: npm i -g @anthropic-ai/claude-code)"
            ) from err

    async def _iterate_sdk(self, req, prompt, options, collected, collected_think, usage):
        """Сообщения SDK с таймаутом на каждое и уборкой процесса CLI.
        Wall-clock: work-дедлайн держит ИНДЕПЕНДЕНТНЫЙ таймер (asyncio.timeout_at
        вокруг цикла), а не «остаток до дедлайна» на каждом сообщении — поток
        служебных сообщений CLI побеждал абсолютный дедлайн: wait_for с
        remaining≈0 мгновенно завершался по уже готовому сообщению, и прогон
        жил в молчаливом потреблении сколь угодно долго (AH-297 14.12:
        тестировщик 17 часов молча занимал слот при work-бюджете 60 минут).
        """
        import asyncio

        loop = asyncio.get_running_loop()
        t = req.timeouts or {}
        start_to = float(t.get("start", 300))
        work_to = float(t.get("work", 1800))
        turn_idle = float(t.get("turn_idle") or 0)
        deadline = loop.time() + work_to
        gen = self._sdk.query(prompt=prompt, options=options)
        started = False
        turns = 0
        last_turn_id = None
        try:
            async with asyncio.timeout_at(deadline):
                while True:
                    if not started:
                        remaining = start_to
                    else:
                        remaining = max(0.0, deadline - loop.time())
                        if turn_idle > 0:
                            remaining = min(remaining, turn_idle)
                    try:
                        message = await asyncio.wait_for(gen.__anext__(), timeout=remaining)
                    except StopAsyncIteration:
                        break
                    except asyncio.TimeoutError:
                        if loop.time() >= deadline:
                            raise RunnerTimeout("work") from None
                        if started and turn_idle > 0:
                            raise RunnerTimeout("turn_idle") from None
                        raise RunnerTimeout("start") from None
                    started = True
                    # ход = ответ модели, как в max_turns SDK: его блоки приходят отдельными
                    # сообщениями с общим message_id (AH-383 23.12: 60 «ходов» = 20 ответов)
                    if await self._emit_message(req, message, collected, collected_think, usage):
                        mid = getattr(message, "message_id", None)
                        turns += int(mid is None or mid != last_turn_id)
                        req.turn_state["turns"] = turns
                        last_turn_id = mid
                    if req.soft_turns and turns >= req.soft_turns:
                        # мягкий лимит: сессия длинная — ход дорожает (кэш = ходы x
                        # префикс), внимание размывается. Завершаем; прогресс — в
                        # чеклисте/коммитах; следующий прогон = свежая сессия + handoff
                        await req.emit(
                            "system", text=f"мягкий лимит ходов ({req.soft_turns}) — смена сессии"
                        )
                        raise RunnerSoftLimit(str(req.soft_turns)) from None
        except TimeoutError:
            # сработал независимый wall-clock (asyncio.timeout_at): бюджет работы
            # исчерпан независимо от того, как часто поток подаёт сообщения
            raise RunnerTimeout("work") from None
        finally:
            try:
                await gen.aclose()
            except Exception:
                pass
        return turns

    async def run(self, req: RunRequest) -> RunReport:
        full_prompt = _build_prompt(req)
        prompt = req.resume_prompt if (req.resume_session_id and req.resume_prompt) else full_prompt
        await req.emit("prompt", text=prompt, data={"resumed": bool(req.resume_session_id)})
        opts_cls = _options_cls(self._sdk)
        fields = {f.name for f in dataclasses.fields(opts_cls)}
        if req.agent_dir and req.worktree_path:
            mode = _link_agent_dir(req.agent_dir, req.worktree_path)
            note: str | None = f"папка инструментов подключена ({mode}): {req.agent_dir} → .claude"
        else:
            # прогон без worktree (анализ, QA): временная ссылка в корне проекта
            note = await link_tools_for_cwd(req.agent_dir, req.cwd_path)
        if note:
            await req.emit("system", text=note)
        try:
            try:
                return await self._run(req, prompt, opts_cls, fields)
            except Exception as err:  # noqa: BLE001 — фолбэк на свежую сессию при потере resume
                if req.resume_session_id and _is_missing_session_error(err):
                    await req.emit(
                        "system",
                        text="сессия для --resume недоступна — прозрачный переход на свежую сессию",
                    )
                    req.resume_session_id = None
                    req.resume_prompt = None
                    req.submitted_report = None
                    return await self._run(req, full_prompt, opts_cls, fields)
                raise
        finally:
            await unlink_tools_for_cwd(req.agent_dir, req.cwd_path)

    async def _run(self, req, prompt, opts_cls, fields) -> RunReport:
        options = opts_cls(**_options_kwargs(req, fields))
        attach_harness(self._sdk, req, options, fields)
        env = _sdk_env(
            req.provider,
            command_timeout_seconds=req.command_timeout_seconds,
            run_id=req.run_id,
        )
        if req.ask_person is not None:
            # инструмент ask_person ждёт человека минутами: лимит на вызов MCP-инструмента
            # не должен обрывать ожидание (craft-anything поднимает его для длинных сборок)
            env = {**env, "MCP_TOOL_TIMEOUT": env.get("MCP_TOOL_TIMEOUT") or ASK_TOOL_TIMEOUT}
        if env and "env" in fields:
            # современный путь: окружение живёт ТОЛЬКО в опциях этого SDK-вызова,
            # os.environ процесса не трогается — параллельные прогоны с разными
            # подключениями не перезаписывают токены/модели друг у друга
            # (раньше env всегда шёл в os.environ без локи: второй прогон
            # уводил первый на чужой токен, анализ 11.11.2026)
            options.env = env
            return await self._run_env(req, prompt, options, None)
        if env:
            # legacy-SDK без поля env у опций: окружение ставится в os.environ
            # всего процесса — сериализуем такие прогоны, иначе два параллельных
            # прогона с разными подключениями уйдут с чужим токеном (анализ 30.10)
            async with _ENV_LOCK:
                return await self._run_env(req, prompt, options, env)
        return await self._run_env(req, prompt, options, None)

    async def _run_env(self, req: RunRequest, prompt: str, options, env: dict | None) -> RunReport:
        """Сам прогон: окружение провайдера в os.environ только на время
        прогона (legacy-путь — под _ENV_LOCK), таймауты, сбор текста отчёта."""
        import os

        saved_env = None
        if env:
            saved_env = {k: os.environ.get(k) for k in env}
            os.environ.update(env)
        collected: list[str] = []
        collected_think: list[str] = []
        usage: dict = {"input": 0, "output": 0, "cache": 0, "total": 0, "last_context": 0}
        turns = 0
        try:
            turns = await self._iterate_sdk(req, prompt, options, collected, collected_think, usage)
        except RunnerTimeout as err:
            kind = err.args[0] if err.args else "work"
            await req.emit("system", text=f"timeout: {kind}")
            if req.submitted_report is not None:
                # отчёт уже принят — модель зависла на «финальной фразе»: этап
                # сдан, повторять его нельзя (4 прогона / 17.5M, 21–25.12)
                return req.submitted_report
            phase = {"start": "старт", "turn_idle": "ожидание ответа модели"}.get(kind, "работа")
            code = {"start": "timeout_start", "turn_idle": "timeout_idle"}.get(kind, "timeout_work")
            return RunReport(
                status="failed",
                summary_md=f"Таймаут прогона ({phase}) — процесс агента остановлен демоном",
                outcome_code=code,
            )
        except RunnerSoftLimit as err:
            # Урожай смене сессии не пережить (collected живёт только здесь):
            # если агент УЖЕ вернул отчёт по контракту, а сессия докрутилась до
            # мягкого лимита на фоновых уведомлениях — потерять отчёт значило
            # сжечь весь круг и начать его заново (AH-293 14.12: VERIFIED-отчёт
            # тестировщика написан в 08:42, четыре смены сессии отбрасывали его
            # до 09:20, токены горели на ответах устаревшим уведомлениям).
            # Не failed-дефект: плановая смена сессии до деградации длинного
            # контекста; прогресс в чеклисте/коммитах, handoff уйдёт в контекст
            harvest = req.submitted_report or self._harvest(collected, collected_think)
            if harvest is not None:
                await req.emit(
                    "system",
                    text=f"мягкий лимит ходов ({err}) — из сессии извлечён отчёт по контракту",
                )
                await req.emit(
                    "report",
                    text=harvest.summary_md,
                    data={
                        "status": harvest.status,
                        "proposed_transition": harvest.proposed_transition,
                    },
                )
                return harvest
            await req.emit("system", text="смена сессии (мягкий лимит ходов)")
            return RunReport(
                status="failed",
                summary_md=f"Мягкий лимит ходов ({err}) — плановая смена сессии: "
                f"прогресс в чеклисте и коммитах, следующий прогон "
                f"продолжит с открытых пунктов",
                outcome_code="soft_turns",
            )
        finally:
            if saved_env is not None:
                import os

                for k, v in saved_env.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v
        if req.submitted_report is not None:
            report = req.submitted_report
        else:
            report = parse_report("\n".join(collected))
            if report.outcome_code == "no_report" and collected_think:
                # финальный ответ пришёл thought-блоком (GLM-мост иногда кладёт
                # ответ модели в reasoning): текст ассистента пуст, но отчёт в
                # сессии есть — терять его нельзя
                alt = parse_report("\n".join(collected + collected_think))
                if alt.outcome_code != "no_report":
                    report = alt
        if report.status == "failed" and (
            req.turn_state.get("max_turns_hit") or turns >= req.max_turns
        ):
            # исчерпание жёсткого лимита ходов: код для resume-логики демона
            # (раньше распознавалось подстрокой "Reached maximum number of turns")
            report.outcome_code = "turns_limit"
        if apply_migration_outcome(report, bool(req.turn_state.get("migration_activated"))):
            pass  # исход уже перекодирован (см. функцию)
        await req.emit(
            "report",
            text=report.summary_md,
            data={"status": report.status, "proposed_transition": report.proposed_transition},
        )
        return report

    def _harvest(self, collected: list[str], collected_think: list[str]) -> RunReport | None:
        """Отчёт по контракту из текстов сессии (перед сменой сессии):
        сначала текст ассистента, при no_report — вместе с thought-блоками.
        None = отчёта нет, плановая смена сессии без потерь."""

        def _has(text: str) -> bool:
            return parse_report(text).outcome_code != "no_report"

        if collected and _has("\n".join(collected)):
            return parse_report("\n".join(collected))
        if collected_think and _has("\n".join(collected + collected_think)):
            return parse_report("\n".join(collected + collected_think))
        return None

    async def _emit_message(
        self,
        req: RunRequest,
        message,
        collected: list[str],
        collected_think: list[str],
        usage: dict,
    ) -> bool:
        """Обработка сообщения SDK; True = это был ХОД ассистента (для мягкого
        лимита — tool-результаты и служебные сообщения ходами не считаются:
        раньше лимит втрое агрессивнее задуманного — VITRINA-1, 02.11)."""
        subtype = getattr(message, "subtype", None)
        if subtype == "error_max_turns":
            # исчерпан жёсткий лимит ходов — точный исход для resume-логики
            req.turn_state["max_turns_hit"] = True
        if subtype == "init":
            # SDK >= 0.2.x: данные init лежат в message.data (словарь), а не в
            # атрибутах — раньше session_id всегда читался как None, resume
            # молча не включался, и каждый ретрай стартовал с чистого листа
            init = getattr(message, "data", None) or {}
            await req.emit(
                "system",
                text="сессия агента запущена",
                data={
                    "model": init.get("model", getattr(message, "model", None)),
                    "cwd": init.get("cwd", getattr(message, "cwd", None)),
                    "tools": init.get("tools", getattr(message, "tools", None)),
                    "session_id": init.get("session_id", getattr(message, "session_id", None)),
                },
            )
            return False
        _accumulate_usage(message, usage)
        if usage.get("total"):
            await req.emit("usage", data=dict(usage))
        content = getattr(message, "content", None)
        if content is None and getattr(message, "result", None) is not None:
            # ResultMessage: итоговый текст (не ход); subtype несёт исход сессии
            # (error_max_turns — исчерпан жёсткий лимит ходов)
            collected.append(str(message.result))
            return False
        assistant_turn = _is_assistant_message(message)
        for block in content or []:
            btype = type(block).__name__
            text = getattr(block, "text", None)
            thinking = getattr(block, "thinking", None)
            name = getattr(block, "name", None)
            if name and hasattr(block, "input"):  # ToolUseBlock
                raw_inp = getattr(block, "input", None)
                tool_data: dict = {"input": _tool_input_for_log(name, raw_inp)}
                tuid = getattr(block, "id", None)
                if tuid:
                    tool_data["tool_use_id"] = str(tuid)
                await req.emit("tool", text=name, data=tool_data)
                # FNR-21 FR-1.3: авто-мост нативного TodoWrite → живой чеклист задачи
                if name == "TodoWrite" and req.checklist_sync is not None:
                    await _mirror_todowrite(req, raw_inp)
            elif (
                btype == "ToolResultBlock"
                or hasattr(block, "content")
                and text is None
                and name is None
            ):
                res_data: dict | None = None
                tuid = getattr(block, "tool_use_id", None)
                is_err = bool(getattr(block, "is_error", False))
                if tuid or is_err:
                    res_data = {}
                    if tuid:
                        res_data["tool_use_id"] = str(tuid)
                        # FNR-21 FR-8.1: метаданные обрезки из PostToolUse-хука
                        meta = req.truncation_meta.pop(str(tuid), None)
                        if meta:
                            res_data.update(meta)
                    if is_err:
                        res_data["is_error"] = True
                await req.emit(
                    "tool_result",
                    text=_tail(str(getattr(block, "content", "")), 2000),
                    data=res_data,
                )
            elif thinking:
                collected_think.append(thinking)
                await req.emit("thinking", text=thinking)
            elif text:
                collected.append(text)
                await req.emit("thinking", text=text)
        return assistant_turn


def _is_assistant_message(message) -> bool:
    """Ход = сообщение ассистента. SDK-сообщения различаются по имени класса
    (AssistantMessage / UserMessage / ResultMessage) или полю type; фолбэк —
    роль во вложенном message и эвристика по контенту (тестовые фейки):
    сообщение, состоящее только из tool-результатов, ходом не считается."""

    def _is_result_block(block) -> bool:
        # тот же предикат, что в разборе блоков (_emit_message)
        return type(block).__name__ == "ToolResultBlock" or (
            getattr(block, "text", None) is None
            and getattr(block, "name", None) is None
            and hasattr(block, "content")
        )

    mtype = getattr(message, "type", None)
    if mtype is not None:
        return str(mtype) == "assistant"
    cls = type(message).__name__
    if cls in ("AssistantMessage", "SDKAssistantMessage"):
        return True
    if cls in (
        "UserMessage",
        "SDKUserMessage",
        "SystemMessage",
        "SDKSystemMessage",
        "ResultMessage",
        "SDKResultMessage",
    ):
        return False
    inner = getattr(message, "message", None)
    role = inner.get("role") if isinstance(inner, dict) else getattr(inner, "role", None)
    if role:
        return str(role) == "assistant"
    content = getattr(message, "content", None)
    if isinstance(content, str):
        return True
    if isinstance(content, list) and content:
        return not all(_is_result_block(block) for block in content)
    return bool(content)


def _uget(usage, key: str) -> int:
    """usage бывает dict (ResultMessage) и объектом anthropic (AssistantMessage.message)."""
    if usage is None:
        return 0
    val = usage.get(key, 0) if isinstance(usage, dict) else getattr(usage, key, 0)
    return int(val or 0)


def _accumulate_usage(message, acc: dict) -> None:
    """Прибавляет usage к накопителю; `last_context` — input+cache последнего ХОДА. Итог сессии
    (ResultMessage, есть num_turns) несёт usage за всю сессию — окно им не задаётся (AH-383)."""
    u = getattr(message, "usage", None)
    if u is None:  # у AssistantMessage usage внутри исходного Message (message.message)
        u = getattr(getattr(message, "message", None), "usage", None)
    raw_in = _uget(u, "input_tokens")
    raw_out = _uget(u, "output_tokens")
    raw_cache = _uget(u, "cache_read_input_tokens") + _uget(u, "cache_creation_input_tokens")
    if not (raw_in or raw_out or raw_cache):
        return
    acc["input"] += raw_in
    acc["output"] += raw_out
    acc["cache"] += raw_cache
    acc["total"] = acc["input"] + acc["output"] + acc["cache"]
    if (raw_in or raw_cache) and not hasattr(message, "num_turns"):
        acc["last_context"] = raw_in + raw_cache


def _short_input(inp, n: int = 400) -> dict | None:
    """Краткая форма аргументов инструмента для лога (без сырья целиком)."""
    if isinstance(inp, dict):
        return {k: _tail(str(v), 200) for k, v in list(inp.items())[:6]}
    if inp is None:
        return None
    return {"raw": _tail(str(inp), n)}


def _tool_input_for_log(tool_name: str, inp) -> dict | None:
    """Структурированные аргументы инструмента для красивого рендера в RunLogPanel
    (FNR-21 FR-8.2): сохраняет команду Bash и строки diff для Edit/Write с
    безопасным лимитом размера."""
    if not isinstance(inp, dict):
        return _short_input(inp)
    if tool_name == "Bash":
        out = {}
        if "command" in inp:
            out["command"] = _tail(str(inp["command"]), 1500)
        if "description" in inp:
            out["description"] = str(inp["description"])[:300]
        return out or _short_input(inp)
    if tool_name == "Edit":
        out = {}
        for k, lim in (
            ("file_path", 400),
            ("old_string", 3000),
            ("new_string", 3000),
        ):
            if k in inp:
                val = str(inp[k])
                out[k] = val if len(val) <= lim else val[:lim] + "\n…[сокращено]"
        if "replace_all" in inp:
            out["replace_all"] = bool(inp["replace_all"])
        return out or _short_input(inp)
    if tool_name == "Write":
        out = {}
        if "file_path" in inp:
            out["file_path"] = str(inp["file_path"])[:400]
        if "content" in inp:
            val = str(inp["content"])
            out["content"] = val if len(val) <= 3000 else val[:3000] + "\n…[сокращено]"
        return out or _short_input(inp)
    return {k: _tail(str(v), 300) for k, v in list(inp.items())[:6]}


def _is_missing_session_error(err: Exception) -> bool:
    """True — ошибка SDK/CLI «сессия для --resume не найдена/истекла» (FR-2.3)."""
    msg = str(err or "").lower()
    return any(
        mark in msg
        for mark in (
            "no conversation found",
            "session not found",
            "could not find session",
            "session expired",
            "invalid session",
        )
    )


async def _mirror_todowrite(req: RunRequest, raw_inp) -> None:
    """Зеркалирует встроенный TodoWrite Claude Code в живой чеклист задачи."""
    if not isinstance(raw_inp, dict):
        return
    todos = raw_inp.get("todos")
    if not isinstance(todos, list) or not todos:
        return
    items = [
        {"text": str(t.get("content") or t.get("text") or "").strip(), "status": t.get("status")}
        for t in todos
        if isinstance(t, dict) and str(t.get("content") or t.get("text") or "").strip()
    ]
    if not items:
        return
    try:
        res = await req.checklist_sync(kind=None, mode="set", items=items)
        await req.emit(
            "checklist",
            text=f"TodoWrite → чеклист {res.get('kind', '')}: "
            f"{res.get('done', 0)}/{res.get('total', 0)}",
            data=res,
        )
    except Exception:  # noqa: BLE001 — мост не роняет прогон
        pass


from daemon.runner.fake_runner import FakeRunner  # noqa: F401 — реэкспорт (DAEMON_DEMO и fallback демона; тесты)
from daemon.runner.report_contract import (  # noqa: F401 — реэкспорт: демон и тесты импортируют отсюда
    REPORT_CONTRACT,
    REPORT_CONTRACT_BRIEF,
    RunReport,
    _tail,  # разбор блоков сообщений
    is_provider_unreachable,
    parse_report,
)
