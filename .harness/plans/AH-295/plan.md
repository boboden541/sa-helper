# AH-295 — план · СТ FNR_17 §5.2.1 «Строка проекта: пауза и индикаторы»

Дата: 2026-12-12 · Планировщик · Досье: `.harness/plans/AH-295/dossier.md`.

## 1. Цель одной строкой

Каждая строка проекта в боковой панели получает переключатель паузы (⏸/▶, одно нажатие,
тост с числом агентов к остановке), индикаторы пути/остановки (⚠ недоступный путь →
«Проекты»; ◼ идущая остановка; unknown — только подсказка), янтарное тонирование при паузе
и живое обновление из другой вкладки: событие ≤2 с / опрос ≤60 с.

## 2. Объём

- **Атомарная задача** — подзадач не создаются, DAG не строится; работа переносится
  developer-чеклистом из 12 пунктов (карта AC — dossier §8).
- **Бэкенд-часть (малая, обслуживает AC-5.2.1.9):** payload потока
  `GET /api/v1/activity/stream` дополняется разделом `projects`
  [{mnemonic, paused, stopping, pathStatus, pathDetail, pathCheckedAt}] — снапшот-дифф
  стрима (streams.py:36-38) доносит паузу другой вкладки ≤2 с; stopping-запрос выносится
  в общий хелпер. Новых эндпоинтов и миграций НЕТ.
- **Фронт-часть (основная):** типы и метод клиента (`projectPause`), слияние двух
  источников (GET /projects + GET /pipeline-status) по mnemonic, строка варианта А —
  `[мнемоника][название][⚠][◼][⏸/▶][счётчик]` (утверждена владельцем 12.12.2026,
  риск R-08 снят — ответ в хронике задачи), тосты по образцу Board.tsx:454-464,
  фолбэк-опрос 60 с.
- API AH-284/285 (pause + данные), демон, глобальный рубильник §5.1.1, вкладка настроек
  «Проекты» — НЕ трогаются.

## 3. Шаги (TDD)

1. **Red (бэкенд):** тесты `activity_snapshot_includes_project_states`,
   `project_states_snapshot_hides_archived`, `project_states_snapshot_marks_stopping`
   в `tests/backend/test_live_streams.py` (фикстуры test_pause_scenarios.py:82 — UPDATE project).
2. **Green (бэкенд):** `project_states_snapshot()` в usecase/journal/live.py на базе
   `project_conveyor_states` (1 SELECT) + stopping-хелпер в repository/project_queries.py;
   payload streams.py → `{"tasks": …, "projects": …}` (аддитивно, потребители live.ts
   читают только `.tasks`).
3. **Red (фронт):** `frontend/src/tests/projectRow.test.tsx` — тесты AC-5.2.1.1…9 и
   границ (имена — dossier §8); мок клиента, заглушки localStorage/matchMedia до импорта
   App (narrowFilters.test.tsx:25-31), EventSource — stub (runlog.test.tsx:14).
4. **Green (фронт):** client.ts (типы projects/pipelineStatus, метод projectPause);
   live.ts — снапшот `projects` из SSE; App.tsx — разметка строки варианта А,
   оптимистичный toggle с откатом и тостами, интервал опроса 60 с, рефреш /projects;
   styles.css — `.proj.paused` на `--warn/--warn-weak`.
5. **Регресс:** `npm test`, `npm run build`, `npm run lint` (фронт); `pytest tests/backend`
   (бэкенд); чужие тесты не править.
6. **CHANGELOG.md + коммиты** `feat(api): …` и `feat(ui): … (AH-295, СТ FNR_17 §5.2.1)`.

## 4. Тестовый стенд

Манифест `ai-harness/.harness/stand.json` существует (backend :8000, frontend :8088,
postgres :5433 — self-hosted исключение). Порты/схемы/эндпоинты задача не меняет —
правка stand.json не требуется (dossier §6).

## 5. Риски и границы

- +2 SELECT на тик 2 с потока на вкладку — принятый компромисс, при деградации кэш 5 с
  (вне задачи, dossier §7).
- Вложенная интерактивность в строке-кнопке — stopPropagation на правых элементах,
  тест пинит «клик по значку не переключает проект».
- Границы: архив скрыт как сегодня; красный — только глобальная пауза; подтверждение/причина
  при паузе строки НЕ запрашиваются (одно нажатие, канон).

## 6. Карта AC

| AC | Тест (имя) | Пункт чеклиста |
|---|---|---|
| AC-5.2.1.1 | `pause_toggle_one_click_calls_api` | 6 |
| AC-5.2.1.2 | `row_tooltip_names_time_author_reason` | 10 |
| AC-5.2.1.3 | `unavailable_path_icon_tooltip_and_goto` | 7 |
| AC-5.2.1.4 | `unknown_path_no_icon_hint` | 7 |
| AC-5.2.1.5 | `stopping_icon_disappears_when_runs_closed` | 8 |
| AC-5.2.1.6 | `pause_and_path_show_both_indicators` | 8, 9 |
| AC-5.2.1.7 | `pause_toast_counts_agents_to_stop` | 11 |
| AC-5.2.1.8 | `error_rolls_back_row_and_toasts` | 11 |
| AC-5.2.1.9 | `cross_tab_pause_arrives_via_stream` / `poll_fallback_refreshes_row` | 3, 4, 5, 12 |
| границы | `archived_hidden_board_filter_untouched` / `paused_row_tint_is_amber` | 9, 12 |
