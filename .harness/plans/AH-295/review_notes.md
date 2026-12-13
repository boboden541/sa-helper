# AH-295 — рабочие заметки ревью (in_review, черновик)

Дата: 2026-12-12 · Ревьюер · Вердикт формируется; финал — в review_report.md

## Проверено по коду (observed)

- Дифф a822b68..task/AH-295: 17 файлов, из них код — 13 (streams.py, project_queries.py,
  live.py, pipeline.py, client.ts, live.ts, App.tsx, ProjectRow.tsx*, projectRowModel.ts*,
  projectRow.test.tsx*, styles.css, test_live_streams.py, CHANGELOG.md; * — новые).
  POST /projects/{id}/pause (projects.py) и usecase/settings/projects.py в диффе ОТСУТСТВУЮТ —
  данные AH-284 не тронуты. Миграций/docker/env в диффе нет → ось 7 (stand.json) не срабатывает.
- stopping_project_ids (project_queries.py:59-83) — предикат ПОБАЙТНО идентичен удалённому
  инлайн-запросу pipeline.py (select_from TaskRun, join Task по id==task_id, join User по
  id==agent_id, finished_at IS NULL, stop_requested_at IS NOT NULL, is_chat_bot=false,
  group_by Task.project_id). pipeline.py:15 — импорт Task снят, использование отсутствует
  (проверено чтением файла целиком). Docstring status(): по-прежнему «РОВНО 5 запросов».
- live.py:55-79 project_states_snapshot — состав полей ровно {mnemonic, paused, stopping,
  pathStatus, pathDetail, pathCheckedAt}, фильтр архива в Python; activity_payload:82-89.
- streams.py:35 — payload через activity_payload; дифф целиком `if payload != last` (:36-38),
  keep-alive сохранён. ≤2 с механика не изменена.
- client.ts:265-270 projectPause — body {paused, reason: null}; busy в ProjectRow:35-39
  (`if (busy) return`), confirm/prompt отсутствуют в компоненте.
- ProjectRow.tsx:30-32 — сброс override только при согласии row.paused; откат при ошибке :48.
  a11y: правые элементы span role="button" + tabIndex + onKeyDown (Enter/Space) + aria-label;
  вложенных <button> нет. stopPropagation на клик и клавиатуру (:70-77, :100-107).
- projectRowModel.ts:74-86 projectRowTitle — «Пауза с {время} · автор: {имя|—} · {причина|
  причина не указана}»; unknown → «Путь ещё не проверен» (:82); ok → ничего.
- styles.css:98-112 — .proj-ics{margin-left:auto}, .proj.paused только --warn/--warn-weak;
  правило `.proj .badge.num{margin-left:auto}` удалено (grep по src — остатков нет);
  projCounts удалён целиком (grep — 0 вхождений).
- App.tsx:171 loadProjects по [view]; :175-178 subscribeLive один раз ([]); :182-186 pauseSig
  (рефреш /projects при смене состава mnemonic:paused, первый тик — guard `!== ''`);
  :198-208 loadPipeline + setInterval(loadPipeline, 60000) с clearInterval при
  размонтировании/смене view; togglePipeline с confirm не тронут (:210-219).
- live.ts:58-73 — guard `started`, второй EventSource не заводится; :69-71 d.tasks ?? [],
  Array.isArray(d.projects) — сообщение без раздела состояние не сбрасывает.
- path_status в БД server_default 'unknown' (models/core.py:40-42) — в живом срезе всегда
  строка; paused_at tz-aware (core.py:35) — isoformat с офсетом, new Date() корректен.

## Независимая верификация (воспроизведено)

- vitest run: 20 файлов / 139 passed (совпадает с dev_report: 123 baseline + 16 новых).
- ruff check backend/src: All checks passed.
- eslint: чисто; npm run build: (запущено).
- pytest tests/backend: (запущено, ожидание 406).

## Наблюдения ревьюера (черновик вердиктов)

1. [advisory] Гонка вкладок (пункт 10): override сбрасывается только при согласии данных —
   при конфликте «наша пауза → чужой пуск» строка держит optimistic-значение до следующего
   клика по этой строке; сервер — истина, сам healed при следующем взаимодействии,
   для нетронутых проектов чужая пауза видна (AC выполняется). Оценка: приемлемо как
   компромисс анти-мерцания (dossier §5 п.4), в данные не лезет. Не блокер.
2. [nit] sameProjectStates через JSON.stringify (пункт 22): срез потока без name, срез
   /pipeline-status с name → при чередовании каналов лишний re-render сайдбара; pauseSig
   по составу — ложных рефрешей /projects нет. Стоимость — несколько лишних рендеров
   в минуту; функционального вреда нет. Приемлемо; усиление сравнения — опционально.
3. [nit] Двойной GET /projects при собственном переключателе: onSync звит loadProjects,
   затем setLiveStates от loadPipeline меняет pauseSig → повторный loadProjects.
   Безвредно (идемпотентный GET), ускорить можно флагом. Не блокер.
