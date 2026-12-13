# AH-295 — досье этапа «К работе» · СТ FNR_17 §5.2.1 «Строка проекта: пауза и индикаторы»

Дата: 2026-12-12 · Планировщик · Канон: СТ FNR_17 §5.2.1 (лежит вне git, канон — в карточке задачи).
Задача атомарна: подзадачи не создаются, работа переносится developer-чеклистом из 12 пунктов
(бэкенд-часть мала и обслуживает один UI-результат — прецедент одно-карточной работы через две
среды: AH-282 «Демон + API»).

## 1. Канон постановки (перенос из карточки, дословно по смыслу)

- Сейчас строка проекта в боковой панели — мнемоника, название, счётчик открытых задач;
  пауза и недоступный путь никак не видны.
- В каждой строке — переключатель паузы проекта (одно нажатие ставит/снимает; не мешает
  остальным проектам; фильтр доски не меняется): «пауза» → «пуск».
- Индикаторы:
  - недоступный путь — значок предупреждения с подсказкой (деталь + когда проверено;
    нажатие → вкладка «Проекты»);
  - путь не проверен — значка нет, подсказка «Путь ещё не проверен»;
  - идущая остановка — значок остановки, исчезает после закрытия прогонов;
  - пауза — значок + тонирование строки (янтарный; красный — только глобальная пауза).
- Тосты: после постановки — число агентов к остановке; ошибка — строка не меняется,
  тост с текстом ошибки.
- Обновление: события потока (≤2 с) / опрос (≤60 с) — пауза из другой вкладки видна.
- Критерии приёмки (полный список — СТ §5.2.1.7): AC-5.2.1.1/2 — переключатель «пауза»/«пуск»
  с записью времени и автора; подсказка строки называет время, автора, причину.
  AC-5.2.1.3/4 — значки пути (missing/readonly vs unknown). AC-5.2.1.5/6 — значок остановки;
  пауза+путь одновременно — оба индикатора. AC-5.2.1.7/8 — тосты (число агентов; ошибка без
  изменения строки). AC-5.2.1.9 — из другой вкладки ≤60 с / ≤2 с по событию. Карта на чеклист — §8.
- Границы: архивные проекты скрыты как сегодня; данные — §4.5.1/§4.5.2 (готово: AH-284, AH-285
  смержены — HEAD `a822b68 Merge task/AH-285`); глобальный рубильник — §5.1.1 (уже в шапке,
  App.tsx:361-378 — не трогается).
- Макет строки (риск R-08) — согласован с владельцем ДО вёрстки 12.12.2026 (ask_person,
  ответ в хронике задачи): **вариант А** — слева направо `[мнемоника][название][⚠][◼][⏸/▶][счётчик]`,
  значки и кнопка прижаты к правому краю, счётчик крайний справа.

Предусловия: блокеры сняты — AH-279 (Гейт Р1, СТ принят) `done`, AH-284 `done`,
AH-285 `done` (проверено API трекера 12.12.2026). Данные готовы: GET /api/v1/projects отдаёт
isPaused/pausedAt/pausedBy/pauseReason/pathStatus/pathDetail (projects.py:82-87);
POST /api/v1/projects/{id}/pause возвращает {ok, paused, stopRequested} (projects.py:153-169);
GET /api/v1/pipeline-status отдаёт projects[{mnemonic, paused, pathStatus, pathDetail,
pathCheckedAt, stopping}] (pipeline.py:109-120).

## 2. Доменный срез (что смотреть)

| Файл | Роль | Что смотреть |
|---|---|---|
| `ai-harness/frontend/src/app/App.tsx` | ВЕСЬ объект правки строки | строки проектов :287-295 (`[mn][nm][badge]`), загрузка `api.projects()` :163-169 (эффект по `[view]`), `api.pipelineStatus()` :170-182 (только warnings сегодня), глобальный рубильник :184-193 (образец тоста ошибки `toast(err.message,'bad')` :192), warnbar :384-390 |
| `ai-harness/frontend/src/api/client.ts` | клиент и типы | `projects()` тип БЕЗ паузы/пути :232 — расширить; `pipelineStatus()` тип только warnings :218-219 — расширить; `pipelinePause()` :214-217 — образец нового `projectPause` |
| `ai-harness/frontend/src/shared/live.ts` | SSE-слой приложения | один EventSource на вкладку :50; парсит только `.tasks` :52-56 (добавка `projects` безопасна всем потребителям — Board/ListView/approvals читают снапшот задач); фолбэк-поллинг :29-43 (интервал 5 с, очередь); паттерн listeners/apply :18-27 |
| `ai-harness/backend/src/api/controllers/journal/streams.py` | поток событий (механизм AC-5.2.1.9) | цикл тика 2 с :30-40, снапшот-дифф `if payload != last` :36-38 — сообщение уходит ТОЛЬКО при изменении payload: дополнение payload разделом `projects` даёт доставку ≤2 с без нового эндпоинта |
| `ai-harness/backend/src/usecase/journal/live.py` | снапшоты живых данных | `activity_snapshot` :37-50 — образец чистой выборки; рядом добавить `project_states_snapshot` (не-архивные проекты: mnemonic, paused, stopping, pathStatus, pathDetail, pathCheckedAt) |
| `ai-harness/backend/src/usecase/settings/pipeline.py` | источник данных о состояниях | `project_conveyor_states` :47, множество stopping :56-72 (GROUP BY по `stop_requested_at`), payload projects :109-120 — вынести выборку stopping в общий хелпер `repository/project_queries.py` и переиспользовать в обоих местах |
| `ai-harness/backend/src/repository/project_queries.py` | одно-запросный срез состояний | `project_conveyor_states` :22-56: одним SELECT даёт mnemonic/name/paused/archived/path_status/path_checked_at/path_detail — основа снапшота потока |
| `ai-harness/backend/src/api/controllers/settings/projects.py` | API-контракт данных (не менять) | GET /projects поля паузы и пути :82-87; POST /projects/{id}/pause :153-169 |
| `ai-harness/backend/src/usecase/settings/projects.py` | семантика stopRequested | `set_paused` :167-223: stopRequested = незавершённые не-чат прогоны ЗАДАЧ ПРОЕКТА (это и есть «число агентов к остановке» для тоста), при снятии — 0 |
| `ai-harness/frontend/src/features/board/Board.tsx` | ОБРАЗЕЦ оптимистичной правки + отката | `onColDragEnd` :454-464: оптимичный setColumns → api → на ошибке `reloadColumns()` + `toast(err.message,'bad')` — тот же скелет для переключателя паузы |
| `ai-harness/frontend/src/shared/toast.ts` | тосты | `toast(text, kind)` :21-34, kinds ok/auto/bad, авто-скрытие 4.2 с; рендер в App.tsx:413-417 |
| `ai-harness/frontend/src/styles.css` | тонирование и строка | `--warn:#a8690f; --warn-weak:#fdf3e2` :9-10 (светлая) и :24-25 (тёмная) — янтарная пара готова; `.proj` :82-95 и :1322-1324 (flex, `.badge.num{margin-left:auto}`) |
| `ai-harness/frontend/src/features/settings/Settings.tsx` | цель навигации значка ⚠ | хеш-роутинг `#settings/<tab>` :23, вкладка projects :28 → `navigate('#settings/projects')` |
| `ai-harness/frontend/src/tests/narrowFilters.test.tsx` | образец теста с импортом App | заглушки localStorage/matchMedia ДО импорта :25-31 — импорт App тянет store.ts |
| `ai-harness/tests/backend/test_live_streams.py` | ГЗ бэкенд-тестов снапшота | `test_activity_snapshot_and_task_activity` :64, хелперы `_mk_task`/`_mk_run`, TRUNCATE-фикстура `_clean` :41-50 (внимание: project НЕ тронут) |
| `ai-harness/tests/backend/test_pause_scenarios.py` | ГЗ бэкенд-тестов паузы | `test_project_pause_records_all_fields` :191 (ответ `{"ok": True, "paused": True, "stopRequested": 1}` :206), сессии и actor-фикстуры |

## 3. Golden Reference

- **Оптимистичная правка + откат с тостом** — `Board.tsx:454-464`: сначала меняем состояние
  строки, потом POST; успех — перечитать данные; отказ — откат к прежнему состоянию +
  `toast(err.message, 'bad')`. Постановка ссылается на этот скелет («Board.tsx:322-339» —
  номера строк сместились, узор тот же).
- **Тост** — `toast.ts:21-34` + рендер App.tsx:413-417; тост ошибки — App.tsx:192.
- **Доставка ≤2 с** — существующий поток `GET /api/v1/activity/stream`: тик 2 с
  (streams.py:30-40), payload диффится целиком (streams.py:36-38) → добавка `projects`
  в payload доносит паузу другой вкладки ≤2 с БЕЗ нового эндпоинта и без второй
  SSE-связи (один EventSource на вкладку — сложившийся паттерн live.ts:46-73).
- **Фолбэк ≤60 с** — поллинг `GET /api/v1/pipeline-status` интервалом 60 с (в живом слое
  или в App): читает тот же payload проектов с `stopping` и `pathCheckedAt`
  (pipeline.py:109-120); при потоке живом — поллинг страхует, при мёртвом — единственный канал.
- **Данные подсказки строки** — GET /api/v1/projects: pausedAt/pausedBy/pauseReason
  (projects.py:82-87; author_name через LEFT JOIN User — автор мог быть удалён,
  SET NULL → pausedBy=null, в подсказке «автор удалён»/пусто).
- **Число агентов к остановке** — `stopRequested` из ответа POST pause
  (usecase/settings/projects.py:207-223): незавершённые не-чат прогоны задач проекта.
- **Навигация** — `window.location.hash = '#settings/projects'` (Settings.tsx:23) / `navigate()`
  из useApp (App.tsx:388 — образец warnbar).

## 4. Контракт стыка (кто что пишет)

- **Бэкенд AH-284/285 (готово, не менять):** POST /projects/{id}/pause пишет paused/paused_at/
  paused_by/pause_reason + журнал entity=project; GET /projects и GET /pipeline-status отдают
  состояния (разные наборы полей — см. §5 п.2: слияние по mnemonic на клиенте).
- **Поток событий (эта задача, бэкенд-часть):** payload `{"tasks": [...], "projects": [...]}`;
  `projects` = не-архивные, [{mnemonic, paused, stopping, pathStatus, pathDetail, pathCheckedAt}].
  Добавка аддитивна: все текущие потребители live.ts читают только `.tasks` (live.ts:54).
  Бэкенд-тесты фиксируют новый снапшот (test_live_streams.py — расширить).
- **UI (эта задача, фронт-часть):** чтение двух источников + потока; запись — ТОЛЬКО POST pause;
  никакой правки client.ts сверх типов и нового метода.

## 5. Решения дизайна (для исполнителя; где СТ молчит — решение зафиксировано здесь)

1. **Макет строки — утверждён владельцем (вариант А, 12.12.2026):**
   `[span.mn][span.nm][значок ⚠][значок ◼][кнопка ⏸/▶][span.badge.num]`; значки и кнопка —
   перед счётчиком, прижаты вправо (`margin-left:auto` остаётся у счётчика :1324 — сдвигается
   на группу правых элементов). Кнопка паузы — `<button>` внутри строки-`<button>` нельзя
   (вложенные интерактивные) → строка остаётся кнопкой, а правые значки/кнопка — элементами с
   `onClick` + `e.stopPropagation()` (проверить a11y: `role`/`aria-label`, прецедент — бейдж
   уведомлений внутри summary App.tsx:330-334). Альтернатива — переверстать строку в `<div role="button">`;
   исполнитель выбирает по месту, тесты пинят поведение, не тег.
2. **Слияние источников:** список строк — GET /api/v1/projects (уже грузится App.tsx:165):
   имена, счётчики, пауза-мета (pausedAt/pausedBy/pauseReason, pathStatus, pathDetail).
   Живое состояние — GET /api/v1/pipeline-status и поток: per-project paused/stopping/
   pathCheckedAt (pipeline.py:109-120). Ключ слияния — mnemonic. Приоритет живого источника
   для paused/stopping; пауза-мета подсказки — из /projects (рефетчится после собственного
   переключателя и при изменении `pausedProjects`).
3. **Кнопка паузы — одно нажатие, без confirm/prompt:** «одно нажатие ставит/снимает» (канон);
   причина не запрашивается → pauseReason=null → журнал и подсказка «причина не указана»
   (usecase/settings/projects.py:198). Глобальный рубильник (App.tsx:184-193) с confirm —
   НЕ образец для строки проекта.
4. **Оптимистичное состояние + откат:** клик → сразу инвертировать paused в локальном
   состоянии → `api.projectPause(id, to)` → успех: toast ok (постановка: «Проект {mnemonic} на
   паузе — к остановке {stopRequested} агент(ов)»; снятие: «Проект {mnemonic} запущен») +
   перечитать /projects и pipeline-status; отказ: откат строки, `toast(err.message,'bad')`
   (Board.tsx:454-464). Фильтр доски и setProject НЕ трогаются (канон «фильтр доски не меняется»).
5. **Тонирование:** `.proj.paused` — фон `var(--warn-weak)`, левая кромка/значок `var(--warn)`;
   красные `--danger` на строке проекта НЕ использовать (красный — только глобальная пауза,
   канон). Классы по образцу `.proj.active` (:1323), стиль — рядом в styles.css.
6. **Значок пути:** `pathStatus === 'missing' | 'readonly'` → ⚠ (инлайн-SVG по образцу
   рубильника App.tsx:366-375), цвет `var(--warn)`; `title` = `${pathDetail} · проверено
   {pathCheckedAt локальное время}`; клик → `#settings/projects` + `stopPropagation`.
   `pathStatus === 'unknown'` → значка НЕТ, в title строки добавляется «Путь ещё не проверен»
   (отдельного клик-цели нет). `ok` → ничего.
7. **Значок остановки:** `stopping=true` → ◼ (инлайн-SVG, `var(--text2)`); исчезает при
   `stopping=false` — состояние приходит и потоком, и опросом (pipeline.py:117).
8. **Живой слой:** live.ts — парсить `projects` из сообщения в отдельный снапшот
   (`currentLiveProjects()`, слушатели те же); в App — интервал 60 с `api.pipelineStatus()`
   (страховка при мёртвом потоке; существующий вызов :174 переносится в этот тик) и рефреш
   /projects при изменении состава пауз. Тик живого слоя не создаёт вторую SSE-связь.
9. **Бэкенд-снапшот:** `project_states_snapshot(session)` в usecase/journal/live.py —
   `project_conveyor_states` (1 SELECT, project_queries.py:22-56) + stopping-множество
   (GROUP BY, вынести из pipeline.py:56-72 в общий хелпер `repository/project_queries.py`);
   фильтр архива в Python (как pipeline.py:84-86). Стоимость: +2 SELECT на тик 2 с на вкладку —
   принятый компромисс (СНТ на поток не задан; при нагрузке — кэш 5 с, вне этой задачи).
10. **Архив:** строки архивных проектов не рендерятся как сегодня (App.tsx:287 filter
    isArchived; projects payload потока тоже фильтрует архив) — отдельной работы нет, тест
    границы пинит.

## 6. Конвенции и проверки

- Фронт: `npm test` (vitest run), `npm run build`, `npm run lint` в `ai-harness/frontend`;
  node_modules — симлинк на основной чекаут.
- Новый тестовый файл — `frontend/src/tests/projectRow.test.tsx` (компонент/модель строки);
  мок `../api/client` и заглушки localStorage/matchMedia ДО импорта App
  (narrowFilters.test.tsx:25-31); EventSource — `vi.stubGlobal('EventSource', class {})`
  (runlog.test.tsx:14). Чистую логику слияния/подсказок держать в модели без React — по
  образцу boardModel.test.ts.
- Бэкенд: `pytest tests/backend` из каталога `ai-harness` (TEST_DATABASE_URL — .env.example,
  ai_harness_test); расширять `tests/backend/test_live_streams.py` (+ снапшот проектов) —
  фикстура `_clean` НЕ трогает project (test_live_streams.py:41-50), состояния паузы ставить
  UPDATE-ом по образцу test_pause_scenarios.py:82.
- Коммиты: `feat(ui): строка проекта — пауза и индикаторы (AH-295, СТ FNR_17 §5.2.1)` и
  `feat(api): состояния проектов в потоке событий (AH-295, СТ FNR_17 §5.2.1)`; CHANGELOG.md —
  раздел по образцу соседних.
- **stand.json:** манифест существует (`ai-harness/.harness/stand.json`, git-ignored, основной
  чекаут; порты 8000/8088/5433 — self-hosted исключение). Задача портов/схем НЕ меняет; новый
  ЭНДПОИНТ не вводится (аддитивное поле в существующий поток) — пункт «актуализировать
  stand.json» не требуется.
- Демон не трогается; `ruff`-гейт затрагивает только api/usecase/repository правки.

## 7. Риски

- **Нагрузка потока:** +2 SELECT каждые 2 с на открытую вкладку. Оценка: таблицы project/task_run
  малы, запросы индексные; при деградации — кэш снапшота на 5 с (вне задачи, решение §5 п.9).
- **Вложенная интерактивность в строке-кнопке:** невалидный HTML `<button>` в `<button>` —
  сломает клики; решение §5 п.1 (stopPropagation на правых элементах или div-строка) —
  проверить в jsdom, что клик по значку НЕ переключает проект.
- **Поток мёртв (SSE отключён):** обновление только опросом 60 с — это каноничный фолбэк
  («/ опрос (≤60 с)»), отдельного механизма не вводить.
- **Автор паузы удалён (SET NULL):** pausedBy=null — подсказка не должна падать
  («автор: —»), тест края.
- **jsdom и `title`:** подсказка — атрибут `title`, тест проверяет атрибут, не ховер-поведение.

## 8. Карта AC → чеклист → тесты

| AC | Что проверяем | Пункт чеклиста | Тест (имя) |
|---|---|---|---|
| AC-5.2.1.1 | одно нажатие ⏸/▶ → POST pause, время/автор пишет бэкенд (AH-284) | 6 | `pause_toggle_one_click_calls_api` |
| AC-5.2.1.2 | title строки: время, автор, причина («причина не указана» при null) | 10 | `row_tooltip_names_time_author_reason` |
| AC-5.2.1.3 | missing/readonly → ⚠ + title (деталь+когда проверено), клик → #settings/projects | 7 | `unavailable_path_icon_tooltip_and_goto` |
| AC-5.2.1.4 | unknown → значка нет, в подсказке «Путь ещё не проверен» | 7 | `unknown_path_no_icon_hint` |
| AC-5.2.1.5 | stopping=true → ◼, после закрытия прогонов исчезает | 8 | `stopping_icon_disappears_when_runs_closed` |
| AC-5.2.1.6 | пауза + недоступный путь → оба индикатора + тонирование | 8, 9 | `pause_and_path_show_both_indicators` |
| AC-5.2.1.7 | тост после постановки: число агентов к остановке (stopRequested) | 11 | `pause_toast_counts_agents_to_stop` |
| AC-5.2.1.8 | ошибка POST → строка не изменилась, тост с текстом ошибки | 11 | `error_rolls_back_row_and_toasts` |
| AC-5.2.1.9 | событие ≤2 с / опрос ≤60 с — пауза другой вкладки видна | 3, 4, 5, 12 | `cross_tab_pause_arrives_via_stream` / `poll_fallback_refreshes_row` |
| границы | архив скрыт; фильтр доски не меняется; янтарный (не красный) | 9, 12 | `archived_hidden_board_filter_untouched` / `paused_row_tint_is_amber` |

Пункты чеклиста: 2 — клиент/типы, 3 — бэкенд-снапшот потока, 4 — red-тесты бэкенда,
5 — живой слой (SSE + опрос 60 с), 6 — строка варианта А и переключатель, 7 — индикаторы
пути, 8 — значок остановки, 9 — тонирование, 10 — подсказка строки, 11 — тосты,
12 — тесты фронта, границы, регресс и CHANGELOG.
Бэкенд-тесты (пункт 4): `activity_snapshot_includes_project_states`,
`project_states_snapshot_hides_archived`, `project_states_snapshot_marks_stopping`.
