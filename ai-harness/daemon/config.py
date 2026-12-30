"""Конфигурация демона из app_setting (перечитывается на каждом тике)."""

from __future__ import annotations

import sqlalchemy as sa
from repository.models import AppSetting
from sqlalchemy.ext.asyncio import AsyncSession

_DEFAULTS = {
    # FNR-21 FR-9: быстрый тик (5 с вместо 30 с) снижает паразитные простои между этапами
    "daemon.tick_seconds": "5",
    "daemon.timeout_start_seconds": "300",
    "daemon.timeout_work_seconds": "1800",
    # FNR-21 FR-6.4: idle-таймаут тишины модели между сообщениями после init.
    # 600 с, а не 240: длинная ЧЕСТНАЯ генерация (payload ПСИ на 20 КБ одним
    # Write) на медленном провайдере идёт дольше 4 минут — инцидент AH-374
    # 22.12: три прогона ПСИ-составителя убиты на 4–7 минуте, автоблок.
    # Зависания AH-293 (8.5 ч) по-прежнему ловятся.
    "daemon.timeout_turn_idle_seconds": "600",
    # потолок harness_check в сессии агента: не уложившиеся проверки исполняет
    # демон пачкой после прогона (завершённые пачки агентов — до 360 с)
    "daemon.self_check_budget_seconds": "420",
    # N обрывов «модель молчит» подряд на одном статусе — блокировка с уведомлением
    # (сбой среды попытку не тратит, но и не повторяется бесконечно); 0 — выключено
    "daemon.idle_timeout_limit": "3",
    # изыскание (0039): с какого прогона подряд «только заметки» агенту поручение
    # подвести итог и перейти к правкам, с какого — блок; 0 — выключено
    "daemon.notes_streak_directive": "3",
    "daemon.notes_streak_block": "5",
    # FNR-21 FR-4.2: потолок длительности одной Bash-команды (мс → BASH_*_TIMEOUT_MS)
    "daemon.command_timeout_seconds": "300",
    # FNR-21 FR-2: параметры умного --resume (TTL часов, макс. повторов одной сессии,
    # порог контекста в токенах, выше которого стартуем свежую сессию)
    "daemon.resume_ttl_hours": "24",
    "daemon.max_resumes_per_session": "3",
    "daemon.resume_max_context_tokens": "90000",
    # FNR-21 FR-6.2: watermark-миграция контекста — пороги на заполненность окна
    # последнего хода (last_context_tokens); жёлтый = мягкая дозагрузка капсулы,
    # красный = запрет исследований, только финализация
    "daemon.context_handoff_tokens": "90000",
    "daemon.context_hard_stop_tokens": "130000",
    # доли окна модели подключения (25.12.2026): при окне 200k — 150k/180k;
    # абсолютные ключи выше — нижняя граница
    "daemon.context_handoff_ratio": "0.75",
    "daemon.context_hard_ratio": "0.9",
    "daemon.grace_migration_turns": "5",
    # Решение владельца 22.12 (AH-374): документные стадии (qa_ready — составление
    # ПСИ, psi_review — ревизия) пишут большой артефакт посреди шага — их пороги
    # умножаются на этот коэффициент (1.0 = как у всех)
    "daemon.watermark_doc_scale": "1.5",
    # FNR-21 FR-6.4: стоп-краны бюджета (0 = выключен) и лимит миграций на этап
    "daemon.max_tokens_per_run": "4000000",
    "daemon.max_tokens_per_task": "15000000",
    "daemon.budget_cache_weight": "1.0",
    "daemon.max_migrations_per_stage": "3",
    # FNR-21 FR-3.3: строгость гейта claims (strict | auto | warn | off;
    # auto = strict для analyse_task, warn для остальных типов)
    "daemon.claims_policy": "strict",
    "daemon.max_attempts": "3",
    "daemon.retry_pauses_minutes": "1,5,15",
    # лимит ходов SDK на прогон (замысел 5867e2a; до 30.10.2026 ключ
    # существовал только в комментарии — настройка молча не работала)
    "daemon.max_turns": "80",
    # FNR-21 оптимизация 22.12: короткие ходы — дешевле контекст и чаще
    # ёмкие миграции по капсуле
    # общий лимит прогонов на задачу: предупреждение о не сходящемся цикле и
    # стоп (retry_count сбрасывается переходами — цикл «разработка↔ревью»
    # легально сжигал сотни прогонов)
    "daemon.warn_runs_per_task": "20",
    "daemon.max_runs_per_task": "40",
    # мягкий лимит ходов: длинная сессия деградирует (ход дорожает с ростом
    # префикса) — плановая смена сессии до жёсткого потолка
    "daemon.soft_turns": "60",
    # FNR-21 FR-8.1: лимит вывода инструмента в контексте модели (полный вывод
    # пишется в .harness/run-outputs/<run_id>/, агент дочитывает через Read)
    "daemon.tool_output_max_chars": "6000",
    "daemon.read_output_max_chars": "8000",
    # жёсткий бюджет прогона приёмки в минутах (поведение статуса
    # acceptance_budget, ФНР-16): перекрывает daemon.timeout_work_seconds —
    # сквозной прогон ПСИ длиннее обычной разработки
    "daemon.acceptance_budget_minutes": "60",
    "daemon.max_parallel": "4",
    # внешние оракулы (миграция 0021): общий таймаут одной проверки проекта
    # (.harness/checks.json), число прогонов без изменений до блокировки
    # «нет прогресса», ожидание ответа человека на вопрос/согласие посреди
    # прогона, режим политики Bash-команд (enforce | off)
    "daemon.check_timeout_seconds": "600",
    "daemon.stall_runs": "2",
    "daemon.question_wait_minutes": "15",
    # срок ожидания агента после запроса на остановку (СТ FNR_17 §4.3.1.2 п.14,
    # AH-286): 0 — сразу принудительная остановка; нечисловое/отрицательное —
    # по умолчанию; отдельного экрана нет — меняется в базе
    "daemon.stop_grace_seconds": "180",
    "daemon.command_policy": "enforce",
    # политика Bash-команд (концепт Б): настроенные списки ask/refuse
    # (regex по строке) ДОПОЛНЯЮТ встроенные; строка с префиксом «-»
    # УДАЛЯЕТ встроенный паттерн — граница правится владельцем без
    # пересборки. Доверенные хосты «host:port» (запятая/перевод строки) —
    # внешние адреса, записи на которые не спрашивают согласия.
    "daemon.command_ask": "",
    "daemon.command_refuse": "",
    "daemon.command_trusted_hosts": "",
    # защищённые зоны живого контура: HTTP-записи (POST/PUT/PATCH/DELETE)
    # на локальные алиасы с этими портами отказываются (читать можно);
    "daemon.protected_ports": "8000,8088,5433",
    # записи в эти БД клиентскими утилитами отказываются: «host:port/db»
    # или «port/db» (любой хост) через запятую/перевод строки
    "daemon.protected_dbs": "5433/ai_harness",
    # дозор циклов (концепт «печать» 13.12): столько возвратов с верификации
    # подряд без продуктовой дельты — блокировка LOOP_WATCHDOG и уведомление
    # «процессная проблема, не задача»; 0/off — выключено
    "daemon.loop_watchdog_cycles": "3",
    # предохранитель циклов автозеркала: столько автопереходов истории за
    # 10 минут — уведомление «mirror_flapping» (только сигнал: защёлки
    # движка останавливают сам цикл, это контроль «а вдруг что-то ещё»)
    "daemon.flap_window_transitions": "6",
    # уборка ресурсов проб по реестру qa_resource (FNR_18 4.2.3): false —
    # режим диагностики, записи копятся открытыми, ресурсы не гасятся
    "qa.cleanup_enabled": "true",
    # FNR-21 FR-5.3: демонтаж ручного подъёма — демон сам поднимает пробную
    # среду (клон для истории, песок для needs_e2e) до прогона тестировщика
    "daemon.qa_lifecycle_enabled": "true",
    # ночной дозор (FNR_18 4.2.4): осиротевшие записи реестра и Exited-контейнеры
    # проектов задач harness-*; возраст осиротевшего (часы) и защищённые имена
    # (чужие рабочие контуры — через запятую)
    "qa.orphan_sweep_enabled": "true",
    "qa.orphan_age_hours": "24",
    "qa.orphan_protected_names": "fnr8,uatdb",
    # клон-ноды историй о конвейере (FNR-20 4.2.1): тома по конвенции клон-нод
    # без записи реестра старше порога (суток) — уведомление владельцу,
    # автоудалений нет; off/0/false — проверка спит
    "qa.clone_orphan_grace_days": "7",
    # стековые операции (FNR_18 4.2.5): легальный рестарт живого демона из
    # отчёта QA — демон исполняет сам при пустом конвейере; TTL отложенной
    # операции (минуты). Демонтаж после перевода планов QA на песок — ключ
    # выключается (критерий демонтажа СТ 4.3.3)
    "daemon.stack_op_enabled": "true",
    "daemon.stack_op_ttl_minutes": "30",
    # стоп-кран проверок (FNR_19 4.1.3): столько красных пачек программных
    # проверок подряд — блокировка CHECK_FAIL и уведомление владельцу;
    # пачка из одних неизвестностей счётчик не двигает, зелёная обнуляет;
    # 0/off — выключено
    "daemon.check_fail_limit": "3",
    # решение владельца 25.12 (ночь AH-384): синхронного ожидания человека на
    # командах нет — класс ASK отказывается сразу с объяснением; «on» — старое
    # поведение (вопрос и ожидание question_wait_minutes)
    "daemon.command_ask_wait": "off",
    # утренняя сводка за сутки: час UTC, после которого она поднимается раз в
    # сутки (-1 — выключено)
    "daemon.digest_hour": "6",
    # блокировка ребёнка истории без полной постановки (B-1.4): проверка
    # описаний при create_tasks — strict (отказ с перечнем недостающего) | warn | off
    "daemon.task_spec_check": "strict",
    # B-5.4 адресное чтение: Read файла длиннее порога БЕЗ offset/limit
    # отклоняется с подсказкой «найди строки поиском» (0 — выключено)
    "daemon.read_full_max_lines": "400",
    # 26.12.2026: дозор застоя истории — минут без прогонов и переходов детей
    # до уведомления «история стоит» (0 — выключено)
    "daemon.story_stall_minutes": "60",
    # СТ FNR-22 4.1.2: защита ветки истории — вливание, удаляющее больше N строк
    # сданной работы одного соседа (или его файл), не выполняется; off — выключено.
    # Маска исключений дополняет встроенную (lock-файлы, сборка, снимки):
    # шаблоны fnmatch через запятую/перевод строки
    "daemon.merge_guard_max_lines": "10",
    "daemon.merge_guard_exclude": "",
    # СТ FNR-22 4.6.6: защищённые пути — их удаление останавливает вливание
    # задачи в историю и переход истории в «Готово» (off — выключено)
    "merge.protected_paths": ".claude/**",
    # СТ FNR-22 4.6.3: файл-магнит — длиннее порога строк (маски файлов ниже),
    # за окно дней его меняли ≥ N задач; пересчёт раз в сутки. Ключ с суффиксом
    # .<МНЕМОНИКА> (merge.magnet_lines.AH) перекрывает общий для проекта
    "merge.magnet_lines": "600",
    "merge.magnet_globs": "*.css,*.scss,*.less,*.tsx,*.jsx",
    "merge.magnet_window_days": "14",
    "merge.magnet_min_tasks": "2",
    # глобальная папка инструментов (одна на все проекты) — приоритет ниже,
    # чем свой agent_dir агента; ключ пишет backend (usecase/settings/tools.py)
    "agents.tools_dir": "",
}


async def load_daemon_settings(session: AsyncSession) -> dict[str, str]:
    rows = (
        await session.execute(
            sa.select(AppSetting.key, AppSetting.value).where(AppSetting.key.in_(_DEFAULTS.keys()))
        )
    ).all()
    cfg = dict(_DEFAULTS)
    cfg.update(dict(rows))
    return cfg


def retry_pauses_minutes(cfg: dict[str, str]) -> list[int]:
    """Лестница ретраев в минутах. Пустая строка или мусор в app_setting не
    роняют тик запусков IndexError'ом (pauses[-1]) — откат к дефолту 1,5,15
    (анализ 11.11.2026: операторская опечатка вала весь _launch_ready)."""
    value = cfg.get("daemon.retry_pauses_minutes") or ""
    try:
        pauses = [int(x) for x in value.split(",") if x.strip()]
    except ValueError:
        pauses = []
    pauses = [p for p in pauses if p > 0]
    if not pauses:
        pauses = [int(x) for x in _DEFAULTS["daemon.retry_pauses_minutes"].split(",")]
    return pauses


def stop_grace_seconds(cfg: dict[str, str]) -> int:
    """Срок ожидания агента после запроса на остановку (СТ FNR_17 §4.3.1.2 п.14).
    0 — сразу принудительная остановка; нечисловое или отрицательное значение —
    дефолт 180 (мусор в app_setting не роняет тик — образец retry_pauses_minutes)."""
    try:
        value = int(float(cfg.get("daemon.stop_grace_seconds")))
    except (TypeError, ValueError):
        return int(_DEFAULTS["daemon.stop_grace_seconds"])
    if value < 0:
        return int(_DEFAULTS["daemon.stop_grace_seconds"])
    return value


# Документные стадии (решение владельца 22.12, AH-374): пишут большой артефакт
# посреди атомарного шага — пороги миграции контекста им умножаются на
# daemon.watermark_doc_scale
DOC_STAGE_STATUSES = frozenset({"qa_ready", "psi_review"})


def watermark_thresholds(
    cfg: dict[str, str], status_key: str | None, context_window: int | None = None
) -> dict:
    """Пороги watermark-миграции для стадии: жёлтый/красный с масштабом
    документных стадий (watermark_doc_scale, дефолт 1.5); мусор в настройке
    не роняет расчёт — используется дефолт масштаба.

    25.12.2026 (AH-384): фиксированные 90k/130k при окне модели 200k оставляли
    сессии 10–40k на работу — после загрузки задачи сразу перенос. Пороги
    считаются от окна подключения (daemon.context_handoff_ratio/hard_ratio);
    абсолютные ключи — нижняя граница (меньше них пороги не опускаются)."""
    yellow = int(cfg.get("daemon.context_handoff_tokens") or 0)
    hard = int(cfg.get("daemon.context_hard_stop_tokens") or 0)
    if context_window and context_window > 0:
        try:
            y_ratio = float(cfg.get("daemon.context_handoff_ratio") or 0)
            h_ratio = float(cfg.get("daemon.context_hard_ratio") or 0)
        except ValueError:
            y_ratio = h_ratio = 0.0
        if 0 < y_ratio < 1:
            yellow = max(yellow, int(context_window * y_ratio))
        if 0 < h_ratio < 1:
            hard = max(hard, int(context_window * h_ratio))
        if hard and yellow >= hard:
            yellow = int(hard * 0.85)
    if (status_key or "") in DOC_STAGE_STATUSES:
        try:
            scale = float(cfg.get("daemon.watermark_doc_scale"))
        except (TypeError, ValueError):
            scale = 1.5
        yellow = int(yellow * scale)
        hard = int(hard * scale)
    return {
        "handoff": yellow,
        "hard": hard,
        "grace": int(cfg.get("daemon.grace_migration_turns") or 5),
        "max_run_tokens": int(cfg.get("daemon.max_tokens_per_run") or 0),
        "max_task_tokens": int(cfg.get("daemon.max_tokens_per_task") or 0),
    }
