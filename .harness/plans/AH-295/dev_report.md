# AH-295 — отчёт этапа «В работе» (developer) · СТ FNR_17 §5.2.1 «Строка проекта: пауза и индикаторы»

Дата: 12.12.2026 · Исполнитель: Разработчик (агент) · Ветка `task/AH-295`, worktree
`.harness/worktrees/AH-295`. Досье: `.harness/plans/AH-295/dossier.md` (вход: план,
карта AC §8, решения дизайна §5 — соблюдены).

## Реализованные изменения

- **Эндпоинты**: новых НЕТ. Payload существующего `GET /api/v1/activity/stream`
  дополнен аддитивным разделом `projects` [{mnemonic, paused, stopping, pathStatus,
  pathDetail, pathCheckedAt}] (не-архивные) — доставка смены паузы другой вкладки ≤2 с
  (AC-5.2.1.9). Запись паузы — существующий POST `/api/v1/projects/{id}/pause` (AH-284).
- **Таблицы/коллекции**: БЕЗ изменений (никаких миграций; stand.json правки не требует —
  dossier §6).
- **Изменённые файлы**:
  - `backend/src/api/controllers/journal/streams.py` — payload = `activity_payload` (tasks + projects);
  - `backend/src/usecase/journal/live.py` — `project_states_snapshot`, `activity_payload`;
  - `backend/src/repository/project_queries.py` — `stopping_project_ids` (общий хелпер);
  - `backend/src/usecase/settings/pipeline.py` — переиспользует `stopping_project_ids` (4.5.2 и поток — один источник);
  - `frontend/src/api/client.ts` — типы `ProjectInfo`/`ProjectConveyorState`, `api.projectPause`;
  - `frontend/src/shared/live.ts` — снапшот `projects` из SSE (`currentLiveProjects`), сообщение без раздела состояние не сбрасывает;
  - `frontend/src/features/projects/projectRowModel.ts` — чистая модель: слияние по mnemonic, подсказки (title, pathTooltip);
  - `frontend/src/features/projects/ProjectRow.tsx` — строка «вариант А», переключатель паузы (одно нажатие,
    оптимистичная правка + откат + тосты), индикаторы ⚠/◼/⏸/▶ со stopPropagation;
  - `frontend/src/app/App.tsx` — live-подписка, фолбэк-опрос `/pipeline-status` 60 с, рефреш `/projects` при смене пауз, рендер ProjectRow;
  - `frontend/src/styles.css` — `.proj-ics` (прижатая вправо группа), `.proj.paused` на `--warn/--warn-weak` (янтарный);
  - `CHANGELOG.md` — раздел «Строка проекта: пауза и индикаторы».
- **Коммиты**: `e62b3ad feat(api): …`, `1e54ce2 feat(ui): …`.

## TDD-ход

1. **Baseline (до правок)** — зелёный: `pytest tests/backend` 403 passed; `vitest run` 123 passed;
   `npm run build` и `npm run lint` чисто; ruff чисто.
2. **Red (бэкенд)**: 3 теста (`activity_snapshot_includes_project_states`,
   `project_states_snapshot_hides_archived`, `project_states_snapshot_marks_stopping`) — ImportError
   (функций нет). Нюанс: UPDATE paused=true требует и paused_at — CHECK `ck_project_pause_state`.
3. **Green (бэкенд)**: 406 passed, ruff чисто. Коммит feat(api).
4. **Red (фронт)**: `projectRow.test.tsx` — 16 тестов падали (нет model/ProjectRow; App без опроса).
5. **Green (фронт)**: 139 passed (123+16), build и eslint чисто. Коммит feat(ui).

## Верификация (команды и числа)

- `TEST_DATABASE_URL=…host.docker.internal:5433/ai_harness_test python3 -m pytest tests/backend -q` → **406 passed**;
- `npx vitest run` → **20 файлов / 139 passed**;
- `npm run build` → ✓ built; `npm run lint` → чисто; `ruff check backend/src` → All checks passed!;
- `harness_check` → проверок в `.harness/checks.json` не настроено — проверено перечисленными командами.
- jsdom-нюансы теста: EventSource/scrollTo подменены (runlog.test.tsx:14 — образец); `new URL(литерал, import.meta.url)`
  vite переписывает в ассет — сегмент собирается динамически; `?raw`-импорт CSS витест заглушает пустотой — стили читаются `readFileSync`.

## Покрытие карты AC (dossier §8)

| AC | Тест | Статус |
|---|---|---|
| AC-5.2.1.1 | `pause_toggle_one_click_calls_api` | ✓ (один запрос, busy-защита, confirm не зовётся, фильтр доски цел) |
| AC-5.2.1.2 | `row_tooltip_names_time_author_reason` + модельный тест | ✓ («автор: —» при SET NULL, «причина не указана») |
| AC-5.2.1.3 | `unavailable_path_icon_tooltip_and_goto` | ✓ (⚠, title «деталь · проверено», клик → #settings/projects, выбор проекта не сбрасывается) |
| AC-5.2.1.4 | `unknown_path_no_icon_hint` | ✓ (значка нет, «Путь ещё не проверен») |
| AC-5.2.1.5 | `stopping_icon_disappears_when_runs_closed` | ✓ (◼ по потоку, исчезает при stopping=false) |
| AC-5.2.1.6 | `pause_and_path_show_both_indicators` | ✓ (оба индикатора + тонирование) |
| AC-5.2.1.7 | `pause_toast_counts_agents_to_stop` | ✓ («…к остановке 3 агент(ов)» из stopRequested) |
| AC-5.2.1.8 | `error_rolls_back_row_and_toasts` | ✓ (откат строки + toast(err.message,'bad')) |
| AC-5.2.1.9 | `cross_tab_pause_arrives_via_stream` / `poll_fallback_refreshes_row` + бэкенд-снапшот | ✓ (≤2 с по событию; ≤60 с фолбэком; сообщение без projects не сбрасывает состояние) |
| границы | `archived_hidden_board_filter_untouched`, `paused_row_tint_is_amber` | ✓ (архив скрыт; правило `.proj.paused` на --warn, без --danger) |

## Границы соблюдены

- Архивные проекты скрыты как раньше (фильтр `!isArchived` при рендере); глобальный рубильник и
  confirm-диалог §5.1.1 не тронуты; данные AH-284/285 переиспользованы без правки их кода
  (кроме выноса stopping-запроса в общий хелпер — dossier §5 п.9).
- Красная гамма (`--danger`) на строке проекта не используется (проверено тестом).

## Что дальше (вне этой задачи)

- Сквозной e2e-смоук строки на стенде (бэкенд+фронт контейнером) — этап тестирования;
  юнит-покрытие контракта потока и строки готово.
- При деградации потока под нагрузкой — кэш снапшота 5 с (dossier §7, вне задачи).
