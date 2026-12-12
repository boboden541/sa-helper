# AH-292 — план · СТ FNR_17 §4.6.1 «Eve: сценарий паузы и снимок проектов»

Дата: 2026-12-12 · Планировщик · Досье: `.harness/plans/AH-292/dossier.md`.

## 1. Цель одной строкой

Подтверждённое намерение `pipeline_pause` вызывает ТЕ ЖЕ сценарии, что рубильники
интерфейса (глобальная и проектная пауза/снятие — 4.5.1), прямой записи флага больше нет;
намерение знает необязательные проект и причину; снимок состояния Eve дополнен паузами
проектов, состояниями пути, останавливающимися прогонами и живостью демона (источник —
4.5.2); ответ после подтверждения называет число останавливаемых прогонов и срок в минутах.

## 2. Объём

- **Атомарная задача** — подзадач нет, DAG не строится. Одна система (backend, usecase
  assistant). Правки: `eve.py` (ветка 615-627 + `_system_context`), `eve_agent.py`
  (описание/валидация `propose_action`, снимок `projects_status`). Сценарии 4.5.1,
  коллектор 4.5.2, контроллеры, фронт, схема — НЕ трогаются.
- Один новый тестовый файл: `ai-harness/tests/backend/test_eve_pause.py`.
- Миграций нет, stand.json правки не требует (порты/эндпоинты/схемы не меняются).

## 3. Шаги (TDD)

1. **Red:** каркас `test_eve_pause.py` по образцу `test_pause_scenarios.py`
   (помощники `_sandbox_project`/`_task_with_run`; `app_setting` не в TRUNCATE —
   тесты сами снимают `daemon.paused`); намерение через `save_intent(session, user.id,
   {"kind": "pipeline_pause", ...})` + `handle_message(session, user, "да")`
   (образец `test_journal_stage5.py:206-211` — без SDK). Имена тестов — карта AC
   dossier §10.
2. **Green (ветка подтверждения):** тело `eve.py:615-627` заменяется: без проекта →
   `pipeline_uc.pause(session, user, paused=intent["paused"], reason=intent.get("reason"))`;
   с проектом → поиск `Project` по `mnemonic.upper()` (образец `create_task.py:57`),
   не найден → ответ «Проект <мнемоника> не найден», найден →
   `projects_uc.set_paused(session, project.id, user.id, paused=, reason=)`.
   Ответ из `stopRequested` сценария + `stop_grace_seconds` (минуты = ceil(сек/60)):
   «Конвейер приостановлен: останавливается N прогон(ов), ожидание до M мин» /
   «Проект X приостановлен: …» / при снятии — текст сценария без числа прогонов.
3. **Green (регистрация):** `propose_action` — описание инструмента дополняется
   project/reason для pipeline_pause; ДО `register_intent` — проверка существования
   мнемоники (помощник модуль-уровня в `eve_agent.py`, тестируемый без SDK), не найдена →
   «Проект <мнемоника> не найден», намерение не записывается.
4. **Green (снимок):** `projects_status` и `_system_context` пополняются из
   `usecase.settings.pipeline.status` (один источник, только база): пауза проекта,
   pathStatus, останавливающиеся прогоны (stopping/stoppingRuns), живость демона
   (daemonAlive), stopGraceSeconds. Состав ответа инструмента — аддитивно.
5. **Регресс:** полный `pytest tests` зелёный (тесты пауз 4.5.1/4.5.2 не задеты),
   `ruff check ai-harness`, `ruff format --check ai-harness`, `scripts/check_file_length.py`.
6. **CHANGELOG.md + коммит** `feat(eve): пауза конвейера через сценарии 4.5.1 + снимок
   состояния (AH-292, СТ FNR_17 §4.6.1)`.

## 4. Тестовый стенд

Манифест `ai-harness/.harness/stand.json` — в основном чекауте (backend :8000, frontend
:8088, postgres :5433 — self-hosted исключение). Задача портов/эндпоинтов/схем не меняет →
правка stand.json не требуется (dossier §6). Тесты: `TEST_DATABASE_URL` (из контейнера
агента — `host.docker.internal:5433/ai_harness_test`), прогон из каталога `ai-harness`.

## 5. Риски и границы

- `record_and_commit` сценариев коммитит посреди `_confirm_intent` — аудит не рвётся
  (намерение удалено `pop_intent` до этого, ChatMessage пишется после) — dossier §7.
- Тесты снимают `daemon.paused` сами (не в TRUNCATE фикстуры) — dossier §7.
- Границы: удаление проекта через Eve НЕ вводится (СТ §7.2.9); контроллеры/фронт не
  трогаются; прогоны не закрываются ни сценарием, ни Eve (остановку делает демон 4.3.x).

## 6. Карта AC

| AC | Тест (имя в `test_eve_pause.py`) | Пункты чеклиста |
|---|---|---|
| AC-4.6.1.1 | `ac_4_6_1_1_global_pause_via_scenario_journal_author` | 2, 3, 6 |
| AC-4.6.1.2 | `ac_4_6_1_2_project_pause_only_target` | 3, 6 |
| AC-4.6.1.3 | `ac_4_6_1_3_unknown_mnemonic_no_intent` | 4, 5 |
| AC-4.6.1.4 | `ac_4_6_1_4_snapshot_pauses_paths_stopping_alive` | 7, 8 |
| AC-4.6.1.5 | `ac_4_6_1_5_reply_runs_count_wait_minutes` | 3, 6 |
| AC-4.6.1.6 | `ac_4_6_1_6_resume_both_kinds_clear_fields` | 3, 6 |
