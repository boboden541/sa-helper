# Досье AH-306 — демон: уведомление о пути не снимается после правки пути (unknown→ok)

Дата: 2026-12-13 · Планировщик. Источник: qa_report AH-294 §2 (коммит 849581b,
песок harness-ah294; каталог AH-294 живёт в главном чекауте — `.harness`
в .gitignore, в worktree его нет). Диагноз постановки подтверждён по коду
в этом прогоне — все ссылки из постановки сверены.

## 1. Диагноз (подтверждён, ссылки сверены)

1. Правка пути сбрасывает состояние: PATCH проекта при смене path ставит
   `path_status="unknown"`, `path_checked_at=None`, `path_detail=None` —
   `ai-harness/backend/src/usecase/settings/projects.py:143-146` (ШТАТНО:
   прежняя проверка относилась к старому пути; контракт СТ FNR_17 §4.5.2.2
   п.10; тест бэкенда — `tests/backend/test_pipeline_status.py:441`).
2. Демон на тике проверки путей поднимает уведомление только на переходе
   `(ok|unknown) → (missing|readonly)` — `ai-harness/daemon/scheduler/ticks.py:403-409`.
3. Снимает только на `(missing|readonly) → ok` — `ai-harness/daemon/scheduler/ticks.py:411-412`.
4. Переход `unknown → ok` (новый путь проверен и существует) не попадает
   ни в одну ветку → открытое `provider_or_path_down` по мнемонике проекта
   висит вечно. Симптом AH-294: плашка исчезла (pathStatus ok), уведомление в
   колоколе осталось.

Дефект чисто демонский, бэкенд не трогается.

## 2. Семантика фикса (из утверждённой постановки)

При `unknown → ok` демон только что проверил путь проекта и получил ok —
открытое path-уведомление по этой мнемонике устарело и снимается. Случаи
`unknown → ok`:

- правка пути на существующий каталог (сценарий QA AH-294) — главный случай;
- «проверка не завершилась» (таймаут 5 с) на прошлом тике, сейчас путь
  проверен и ok — уведомление по-прежнему устарело (путь доступен), снимается.

Обратная сторона остаётся по СТ §4.2.1.2 п.7: переход В `unknown`
(ok→unknown, missing→unknown — таймаут/отказ ОС) уведомление НЕ трогает —
ложного «восстановления» нет. Ветка raising `(ok|unknown) → (missing|readonly)`
не меняется.

## 3. Правка

`ai-harness/daemon/scheduler/ticks.py:411` — условие resolve расширить с
`in ("missing", "readonly")` до `in ("missing", "readonly", "unknown")`
(или `!= "ok"`; домен значения ограничен CHECK-констрейнтом
`path_status IN ('ok','missing','readonly','unknown')` —
`ai-harness/db/migrations/versions/0025_project_conveyor_state.py:69-71`).
Попутно docstring `_tick_project_paths` (`ticks.py:351-353`) — фраза
«missing|readonly → ok снимает» дополняется unknown.

Миграций нет, схемы/эндпоинты/порты не меняются — `.harness/stand.json`
актуализация не требуется.

## 4. Провайдерные уведомления — БЕЗОПАСНЫ (нюанс постановки закрыт)

Опасение постановки («resolve по мнемонике снимает все открытые события kind —
провайдерное может быть снято по пути») проверено и НЕ подтверждается:
`resolve` фильтрует по `code` И event_key —
`ai-harness/backend/src/usecase/journal/notifications.py:45-50`
(`Notification.code == code, Notification.resolved_at IS NULL` + IN event_keys).
Прерыватель провайдера поднимает своё событие с code=`"SYSTEM"` —
`ai-harness/daemon/runner/circuit.py:96-101`, тик пути резолвит по мнемонике
проекта (`ticks.py:412`) — пересечения кодов нет. Это верно и для текущего
missing→ok, и для нового unknown→ok. (Теоретическая коллизия «проект с
мнемоникой SYSTEM» — `MNEMONIC_RE = ^[A-Z0-9]{2,10}$`, projects.py:29, —
предсуществующая и для missing→ok, фиксом не вводится, вне скоупа.)

## 5. Затронутые тесты (обязательно к правке, иначе гейт не пройдёт)

- `tests/daemon/test_project_paths_tick.py:343-374` —
  `test_unknown_transition_keeps_notification_open` СЕЙЧАС ЗАКРЕПЛЯЕТ ДЕФЕКТ:
  финальный ассерт (`:372`) требует, чтобы unknown→ok НЕ снимал уведомление
  («снимет человек»). Переписать: сегмент missing→unknown (таймаут) остаётся —
  уведомление открыто (СТ п.7); финальный сегмент unknown→ok переворачивается —
  `resolved_at IS NOT NULL`. По постановке (проверка п.1): previous=unknown,
  new=ok → resolve вызван; previous=ok, new=ok → не вызван (ok→ok виден
  по бюджету запросов, п. ниже).
- `tests/daemon/test_project_paths_tick.py:598-630` —
  `test_nft_query_budget_two_statements` (НФТ §4.2.1.5.3: ≤2 обращения к БД
  за шаг): 20 проектов сеются со статусом unknown по умолчанию → после фикса
  каждый unknown→ok даст resolve (UPDATE) → бюджет 2 сломается. Минимальная
  правка: сеять `status="ok"` (`_add_projects(..., status="ok")`) — перехода
  нет, резолвов нет; комментарий `:602` («unknown → ok уведомлений не
  касается») обновить. Альтернатива (не рекомендуется): батчить резолвы одним
  UPDATE с IN по кодам — усложняет код ради теста.

Golden Reference для формы правки и тестов — сам файл
`test_project_paths_tick.py` (тесты AC-4.2.1.3 восстановления `:246-267`,
структура фикстур/хелперов `:80-243`); регресс raising-ветки —
`test_ac_421_2_missing_raises_notification_once`, `test_ac_421_4_readonly_raises_notification`.

## 6. Доменный срез (файлы, роль, что смотреть)

- `ai-harness/daemon/scheduler/ticks.py:340-433` — шаг `_tick_project_paths`:
  чтение проектов, пул проверок, переходы уведомлений, executemany-запись.
  Смотреть ветки `:403-412`.
- `ai-harness/daemon/path_check.py` — формула ok/missing/readonly/unknown
  (не меняется).
- `ai-harness/backend/src/usecase/journal/notifications.py:29-50` —
  raise_event (идемпотент по частичному UNIQUE) и resolve (по code+event_key).
- `ai-harness/backend/src/usecase/settings/projects.py:136-157` — сброс
  состояния при правке пути (ШТАТНО, не меняется).
- `ai-harness/daemon/runner/circuit.py:83-108` — провайдерная ветка того же
  kind (code="SYSTEM"; не меняется).
- `ai-harness/tests/daemon/test_project_paths_tick.py` — весь чеклист шага
  4.2.1 (AC-4.2.1.1–8 + НФТ + ревью B1).
- `ai-harness/CHANGELOG.md` — раздел «Незаголовленное», образец записей FNR_17.

## 7. Границы

- Бэкенд (сброс unknown при правке) — ШТАТНО, не трогается.
- Ветка raising (ok|unknown → missing|readonly) — не меняется (регресс
  AC-4.2.1.2/4).
- Переход В unknown уведомление не трогает (СТ §4.2.1.2 п.7) — остаётся.
- Прерыватель провайдера и его уведомления — не трогаются (см. §4).
- Различение «источника» уведомления (path vs provider) не требуется —
  коды уже разведены (§4); отдельная задача не создаётся.
- СТ FNR_17 лежит вне git (канон в карточке) — расхождение с п.7 старой
  трактовки фиксируется в CHANGELOG и комментариях кода, не правкой СТ.

## 8. Тестовый стенд

`.harness/stand.json` (манифест в главном чекауте; .harness в .gitignore —
снапшот: `stand.json.snapshot` рядом). backend `http://host.docker.internal:8000`,
frontend `http://host.docker.internal:8088`, postgres
`postgresql://harness:harness@host.docker.internal:5433/ai_harness`
(test — `ai_harness_test`). Юнит-прогон: из `ai-harness`,
`TEST_DATABASE_URL=postgresql+asyncpg://harness:harness@host.docker.internal:5433/ai_harness_test`,
`pytest tests/daemon tests/backend`. Правка портов/эндпоинтов/схем не входит —
stand.json не актуализируется.

## 9. Риски

- Риск 1: оставить старый тест как есть → зелёный тест закрепляет дефект.
  Тест `:343-374` правится ОБЯЗАТЕЛЬНО вместе с фиксом (это и есть проверка п.1
  постановки).
- Риск 2: бюджет запросов (НФТ §4.2.1.5.3) — см. §5, сиды в ok.
- Риск 3: не снять уведомление раньше записи статуса: resolve стоит в той же
  ветке перехода до executemany — порядок существующий, не менять.
- Риск 4: массовый первый тик после фикса (много проектов unknown→ok) даст по
  одному UPDATE-резолву на проект с открытым уведомлением — тот же профиль
  затрат, что у существующей raising-ветки; уведомлений с unknown-историей
  немного (резолв идемпотентен по `resolved_at IS NULL`).

## 10. Связь с AH-294

Чеклист AH-294 п.№12 (восстановление-демон) FAILED по этой причине; после
фикса и прохождения конвейера — пере-тест п.№12 силами QA (ре-тест в песке:
битый путь → уведомление поднято; PATCH пути на существующий → ≤2 тика
уведомление снято). Отдельная qa-подзадача не создаётся: пере-тест идет
штатным QA-этапом этой карточки.
