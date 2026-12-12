# AH-292 — dev_report · СТ FNR_17 §4.6.1 «Eve: сценарий паузы и снимок проектов»

Дата: 2026-12-12 · Разработчик · Ветка `task/AH-292` · Досье: `.harness/plans/AH-292`.

## Реализованные изменения

- **Эндпоинты:** нет (API-контроллеры не тронуты — Eve только вызовчик сценариев).
- **Таблицы / Коллекции:** нет (миграций нет, схема не меняется).
- **Изменённые файлы:**
  - `ai-harness/backend/src/usecase/assistant/eve.py` — ветка `pipeline_pause`
    (бывш. :615-627) заменена вызовами сценариев 4.5.1; `_system_context` пополнен
    снимком из коллектора 4.5.2;
  - `ai-harness/backend/src/usecase/assistant/eve_agent.py` — модуль-уровневые
    `propose_intent` / `unknown_project_reply` / `projects_snapshot`; описание
    инструмента `propose_action` дополнено project/reason; `projects_status`
    пополнился из 4.5.2 (своих SQL к daemon.paused больше нет);
  - `ai-harness/tests/backend/test_eve_pause.py` — новый, 6 тестов по карте AC;
  - `ai-harness/CHANGELOG.md` — раздел «Eve: сценарий паузы и снимок проектов».

## Проверка (TDD: RED → GREEN)

- **RED:** все 6 тестов `test_eve_pause.py` падали на старом коде (прямой upsert
  AppSetting, ответ без прогонов/минут, нет propose_intent/projects_snapshot) —
  прогон `pytest tests/backend/test_eve_pause.py` → «6 failed».
- **GREEN:** 6/6 прошли после правок двух файлов.
- **Регресс:** полный `pytest tests` — 638 passed, 0 failed (baseline до правок:
  631 passed + 1 ERROR `test_ac_421_6_archived_project_not_checked` — флак фикстуры,
  изолированно проходит; в финальном прогоне зелёный).
- **Гейты:** `ruff check ai-harness` — чисто; `ruff format --check ai-harness` —
  чисто; `scripts/check_file_length.py` — все файлы ≤800 (eve.py у самой границы:
  799/800, линейка файла исчерпана).

## Ключевые решения

1. Ветка подтверждения осталась в `_confirm_intent` (досье §5.1, новая функция
   не вводится): без проекта → `pipeline_uc.pause(session, user, paused, reason)`,
   с проектом → поиск по `mnemonic.upper()` (образец create_task.py:57) →
   `projects_uc.set_paused(..., user.id, ...)`. DomainError (причина >500) ловится
   как в ветке create_task → «Не получилось: …».
2. Ответ: «Конвейер приостановлен. Прогонов к остановке: N, ожидание до M мин.» /
   «Проект X приостановлен. …»; при снятии — «возобновлён» без счётчика
   (stopRequested=0). Минуты — `ceil(stop_grace_seconds(raw)/60)`, raw читается
   `session.get(AppSetting, "daemon.stop_grace_seconds")` (не paused/пульс).
3. Проверка мнемоники в двух местах (досье §5.2): модуль-уровневая
   `unknown_project_reply(session, mnemonic)` используется и в `propose_intent`
   (до `register_intent`, своя сессия через get_sessionmaker), и в ветке
   подтверждения. Ответ ровно «Проект <МНЕМОНИКА> не найден».
4. Снимок — один источник `usecase.settings.pipeline.status` (4.5.2):
   `projects_snapshot(session=None)` открывает свою сессию для SDK-колбэка.
   `projects_status` аддитивен: прежние `pipeline_paused` (теперь из снимка),
   `active_runs` (детализация прогонов — осталась), `projects` (открытые задачи);
   новые `daemon_alive`, `stopping_runs`, `paused_projects`, `stop_grace_seconds`,
   `project_states`[{mnemonic, paused, pathStatus, pathDetail, stopping}].
5. `_system_context` (фолбэк): строка «Конвейер …; демон жив/не отвечает; активные
   прогоны: N, останавливаются: M, ожидание до K мин.» + пометки у проектов
   (« — на паузе», « — путь недоступен (missing: …)», « — останавливается»);
   архивных в снимке 4.5.2 нет — их строка прежняя с пометкой «(архив)».

## Границы (проверены)

- Удаление проекта через Eve НЕ вводится (СТ §7.2.9) — `delete_project` не тронут.
- Контроллеры API, фронт, сценарии 4.5.1 (`usecase/settings/pipeline.py`,
  `usecase/settings/projects.py`) и коллектор 4.5.2 — без изменений (git diff).
- stand.json правки не требует (порты/эндпоинты/схемы не менялись).

## Пункты чеклиста

1..10 — закрыты (см. отчёт конвейера): каркас тестов №1, AC-тесты №2–№6,
фолбэк-снимок №7, описание/нормализация №8, границы №9, регресс+CHANGELOG+коммит №10.
