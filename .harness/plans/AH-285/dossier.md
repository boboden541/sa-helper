# AH-285 — досье этапа «К работе» · СТ FNR_17 §4.5.2 «Состояние конвейера в API (без диска)»

Дата: 2026-12-11 · Планировщик (`decomposer-methodology`) · История: AH-278 (FNR_17).
Канон: СТ FNR_17 §4.5.2 (строки 1571–1864 главного чекаута) лежит ВНЕ git
(`sa_documentation/`, в worktree отсутствует) — ниже перенесён дословно по существенному.
Задача атомарна: подзадачи НЕ создаются, работа переносится developer-чеклистом из 8
пунктов (карта AC → чеклист — §10).

## 0. Предусловия — сняты (проверено по git-логу 11.12.2026)

- AH-279 «Гейт Р1: validate-doc и утверждение СТ» — done (прецедент `cf6dcce`
  «предусловия сняты (AH-279/AH-280 done)»).
- AH-281 «4.1.2 Единый расчёт состояния конвейера» — done, в ветке: merge `2fd1533`,
  qa VERIFIED 14/14 (`f5c9826`).
- AH-282 «4.2.1 Демон: проверка пути проектов» — done, в ветке: HEAD `726ce73`
  Merge task/AH-282, qa 16/16 (`eb27390`).
- Схема готова: миграция 0025 (`db/migrations/versions/0025_project_conveyor_state.py`)
  в ветке; НОВОЙ МИГРАЦИИ НЕ НУЖНО — 4.5.2 только читает написанное.

Примечание: шаг остановки демона СТ §4.3.1 (AH-286, ветка `task/AH-286` — пишет
`task_run.stop_requested_at` и читает `daemon.stop_grace_seconds`) ЕЩЁ НЕ СЛИТ в main.
Для 4.5.2 это не блокер: 4.5.2 только ЧИТАЕТ `stop_requested_at` (поле в схеме с 0025)
и значение `app_setting` — демо́нская запись придет с merge AH-286; тесты пишут отметки
прямо в базу.

## 1. Входной шлюз — пройден

1. Работа распознаваема: два GET-метода одного контроллера + сценарий правки проекта,
   одна система (backend API).
2. Критерии проверяемы: AC-4.5.2.1–10 (СТ §4.5.2.8) — каждый с методом проверки
   (тест с подменой диска / тест по случаю / замер); НФТ §4.5.2.6 — со счётчиком
   запросов и замером времени.
3. Системы: backend (единственная меняется); контракт — состав ответов
   `GET /pipeline-status` и `GET /projects` (§4 и §5 ниже). Потребители — 5.1.1/5.1.2/5.2.1
   (UI) — в задачу НЕ входят; фронт-клиент уже дженерик к доп. полям
   (`frontend/src/api/client.ts:218-219` читает только warnings.level/message/goto).

## 2. Канон: как будет (СТ §4.5.2.2, дословно по существенному)

1. **Без диска.** Ответ о состоянии не обращается к файловой системе: состояние пути
   читается из базы.
2. **Тип предупреждения.** Каждое предупреждение получает тип: `project_path_unavailable`
   — путь проекта недоступен; `no_active_connection` — не выбрано активное подключение.
   Прежний состав полей (уровень, текст, маршрут) сохраняется.
3. **Предупреждение о пути.** Одно на проект с состоянием `missing` ИЛИ `readonly`
   вне архива: уровень `danger`, текст «Путь проекта <мнемоника> недоступен», имя проекта,
   техническая деталь, маршрут — вкладка «Проекты». (Слово «приостановлен» в тексте
   не употребляется — §4.5.2.4, поле message.)
4. **Состояния проектов.** По каждому проекту вне архива: мнемоника, название, признак
   паузы, состояние пути, техническая деталь, время последней проверки и признак
   «идёт остановка» — есть ли у задач проекта незавершённые прогоны с запросом на остановку.
5. **Живость демона.** Демон отвечает, если его пульс не старше 150 секунд — тот же порог,
   что у проверки здоровья контейнера демона.
6. **Активные прогоны.** Число незавершённых прогонов агентов без чат-ботов и число тех
   из них, у которых есть запрос на остановку.
7. **Паузы.** Признак глобальной паузы и число проектов на паузе вне архива.
8. **Срок ожидания.** Срок ожидания агента при остановке в секундах — значение параметра
   демона.
9. **Список проектов.** Каждый элемент списка проектов дополнительно отдаёт: признак
   паузы, время паузы, имя автора паузы, причину паузы, состояние пути и техническую
   деталь. (Перечень ВСЕХ проектов с флагом isArchived сохраняется — «вне архива»
   относится только к массиву `projects` ответа pipeline-status; AC-4.5.2.5 тоже
   про pipeline-status.)
10. **Сброс состояния пути.** При изменении пути сценарий правки сбрасывает состояние
    пути в «не проверен» и очищает время проверки и деталь — до следующей проверки
    демоном. Изменение остальных полей состояние не трогает.
11. **Пульс отсутствует** (демон ни разу не запускался): живость — «не отвечает».
12. **Пульс повреждён** (не разбирается как время): живость — «не отвечает», ошибка
    не возникает.
13. **Не входит в задачу.** Запись состояний (демон — 4.2.1/4.3.1; сценарии паузы —
    4.5.1); показ в интерфейсе (5.1.1, 5.1.2, 5.2.1); `GET /api/v1/pipeline-paused` —
    без изменений.

## 3. Контракт `GET /api/v1/pipeline-status` (СТ §4.5.2.4, дословно)

Описание: возвращает состояние конвейера: глобальную паузу, живость демона, активные
прогоны, предупреждения и состояния проектов. Параметров нет (сессия — в cookie).
Коды: 200 собрано; 401 требуется вход.

| Параметр | Тип | Источник |
|---|---|---|
| `paused` | boolean | `app_setting.value` ключ `daemon.paused` |
| `daemonAlive` | boolean | `app_setting.value` ключ `daemon:heartbeat`, сравнение с текущим временем (≤150 c) |
| `activeRuns` | number | `task_run` — число строк с пустым `finished_at` (агенты без чат-ботов) |
| `stoppingRuns` | number | `task_run.stop_requested_at` — непустые среди незавершённых (≤ activeRuns) |
| `pausedProjects` | number | `project.paused` — число строк «истина» вне архива |
| `stopGraceSeconds` | number | `app_setting.value` ключ `daemon.stop_grace_seconds` (0 — сразу принудительная остановка) |
| `warnings` | Array&lt;Warning&gt; | может быть пустым |
| `projects` | Array&lt;ProjectState&gt; | вне архива, порядок — по мнемонике |

**Warning:** `kind` (`project_path_unavailable`|`no_active_connection`), `level`
(`warn`|`danger`), `message` (текст для человека; слово «приостановлен» не употребляется),
`goto` (маршрут), `project` (условно: мнемоника — только для project_path_unavailable),
`techDetail` (условно: только для project_path_unavailable; источник `project.path_detail`).

**ProjectState:** `mnemonic`, `name`, `paused`, `pathStatus` (`ok|missing|readonly|unknown`),
`pathDetail` (nullable), `pathCheckedAt` (nullable), `stopping` (у задач проекта есть
незавершённые прогоны с запросом на остановку).

Пример (200): `{"paused": false, "daemonAlive": true, "activeRuns": 2, "stoppingRuns": 1,
"pausedProjects": 1, "stopGraceSeconds": 180, "warnings": [{"kind":
"project_path_unavailable", "level": "danger", "message": "Путь проекта TEST недоступен",
"goto": "#settings/projects", "project": "TEST", "techDetail": "Каталог не существует:
~/Desktop/test_project"}], "projects": [{"mnemonic": "TEST", "name": "Тестовый проект",
"paused": false, "pathStatus": "missing", "pathDetail": "Каталог не существует:
~/Desktop/test_project", "pathCheckedAt": "2026-12-08T10:16:31+00:00", "stopping": false}, …]}`

## 4. Контракт `GET /api/v1/projects` (СТ §4.5.2.5, дословно по новому)

Перечень ВСЕХ проектов (порядок по мнемонике, состав прежний: id, name, mnemonic, path,
baseBranch, isArchived, description, openCount) ПЛЮС новые поля каждого элемента:

| Поле | Тип | Источник |
|---|---|---|
| `isPaused` | boolean | `project.paused` |
| `pausedAt` | string nullable | `project.paused_at` |
| `pausedBy` | string nullable | `user.name` по `project.paused_by` (автор мог быть удалён — SET NULL) |
| `pauseReason` | string nullable | `project.pause_reason` |
| `pathStatus` | string | `project.path_status` (`ok|missing|readonly|unknown`) |
| `pathDetail` | string nullable | `project.path_detail` |

Коды: 200 (может быть пустым); 401. Формат времени в примерах СТ — ISO
`2026-12-08T10:16:31+00:00` (в коде — `.isoformat()`, как в
`api/controllers/journal/runs.py:72`; `str()` даёт пробел вместо «T» — не подходит).

## 5. НФТ (СТ §4.5.2.6) и AC (СТ §4.5.2.8)

НФТ: (1) время ответа состояния ≤ 200 мс при 5 проектах и 100 незавершённых прогонах —
замер в тесте на наполненной базе; (2) обращений к базе за один запрос состояния ≤ 6
независимо от числа проектов — тест со счётчиком на 20 проектах.

AC-4.5.2.1 `missing` → одно предупреждение `project_path_unavailable` с мнемоникой и
технической деталью; обращений к ФС нет (тест с подменой доступа к диску, фиксирующей
обращения). AC-4.5.2.2 нет активного подключения → `no_active_connection`; оба типа
одновременно, когда верны оба условия. AC-4.5.2.3 пульс старше 150 с / отсутствует /
повреждён → `daemonAlive=false`; свежий — `true`. AC-4.5.2.4 activeRuns/stoppingRuns по
базе; прогоны чат-ботов не учитываются. AC-4.5.2.5 в `projects` (pipeline-status) и в
предупреждениях только проекты вне архива. AC-4.5.2.6 смена пути сбрасывает состояние в
`unknown` и очищает время и деталь; правка названия не трогает. AC-4.5.2.7 список
проектов отдаёт новые поля; у проекта на паузе заполнены время, имя автора и причина.
AC-4.5.2.8 `GET /pipeline-paused` прежний ответ. AC-4.5.2.9 stopGraceSeconds = значению
параметра демона в базе; 0 → 0. AC-4.5.2.10 НФТ выполняются.

## 6. Что есть сейчас (наблюдено в коде, ветка task/AH-285 @ 726ce73)

| № | Факт | Где |
|---|---|---|
| 1 | `status()` собирает предупреждения ходьбой по диску: import `host_to_container`, на каждый не-архивный проект SELECT path + `os.path.isdir`+`os.access` | `backend/src/usecase/settings/pipeline.py:14-55` (диск: :35-44) |
| 2 | Текст предупреждения пути сегодня «Путь проекта {m} недоступен: конвейер приостановлен» — подлежит замене (СТ: без «приостановлен») | `usecase/settings/pipeline.py:46-51` |
| 3 | Обработчик `GET /pipeline-status` — делегация в `pipeline_uc.status` | `api/controllers/settings/pipeline.py:17-22` |
| 4 | `GET /pipeline-paused` — `{paused}` из `daemon.paused`; НЕ менять (AC-4.5.2.8) | `api/controllers/settings/pipeline.py:64-74` |
| 5 | `projects_list` отдаёт id/name/mnemonic/path/baseBranch/isArchived/description/openCount; пауза и путь — нет | `api/controllers/settings/projects.py:31-75` (состав: :63-75) |
| 6 | `update_project` меняет путь через `prepare_path` (создаёт каталог, git init), состояние пути НЕ сбрасывает | `usecase/settings/projects.py:133-148` (path: :139-140) |
| 7 | Готово AH-281: снапшот ВСЕХ проектов РОВНО одним SELECT без фильтра архива → `{id: ProjectConveyorSnapshot(id, mnemonic, name, state, path_checked_at, path_detail)}` | `repository/project_queries.py:22-56`; домен `domain/pipeline_state.py` |
| 8 | Колонки Project: `paused` :34, `paused_at` :35, `paused_by` :37 (FK user SET NULL), `pause_reason` :38, `path_status` :40 (ok/missing/readonly/unknown), `path_checked_at` :43, `path_detail` :44 | `repository/models/core.py:33-44` |
| 9 | `TaskRun.stop_requested_at` :268 (миграция 0025); уникальный индекс активных прогонов `(task_id, agent_id) WHERE finished_at IS NULL` | `repository/models/task.py:233-241,268` |
| 10 | `Task.project_id` NOT NULL (FK project CASCADE) | `repository/models/task.py:37` |
| 11 | Чат-боты: `User.is_chat_bot`, «true только у Eve» | `repository/models/core.py:61` |
| 12 | Демон пишет глобальный пульс КАЖДЫЙ тик: `INSERT … app_setting key='daemon:heartbeat' value=to_char(now() at time zone 'utc', 'YYYY-MM-DD"T"HH24:MI:SS.US')` — НАИВНАЯ UTC ISO-строка | `daemon/scheduler/scheduler.py:75-81` |
| 13 | Порог 150 с закреплён в healthcheck контейнера демона (`age > 150`), комментарий «пульс демона: app_setting daemon:heartbeat обновляется каждым тиком» | `docker-compose.yml:130-141` |
| 14 | Образец подсчёта незавершённых не-чат прогонов (TaskRun ⋈ User.is_chat_bot.is_(False), finished_at IS NULL) | `usecase/settings/pipeline.py:85-94`; по проекту — `usecase/settings/projects.py:200-215` |
| 15 | `stopGraceSeconds` — параметр демона в app_setting; шаг остановки AH-286 (ветка task/AH-286, не слита) читает его, дефолт 180, 0 — сразу принудительно; на стенде ключ меняли пробами (grace=5/3600) | `.harness/plans/STP2-B/qa_report.md:37`; `daemon/config.py` ветки AH-286 (`git show 876a731`) |
| 16 | Формат времени ISO в ответах: `hb.isoformat() if hb else None` | `api/controllers/journal/runs.py:51,72` |
| 17 | Тесты на `GET /pipeline-status` отсутствуют — reshape ответа ничем не ломается; фронт читает только warnings.level/message/goto | grep tests пусто; `frontend/src/api/client.ts:218-219` |
| 18 | Фикстуры: `session` (TRUNCATE операционных, справочники и seed-проект AH живут), `client` (HTTP поверх приложения), `actor_id` (Алексей) | `tests/conftest.py:85-133` |

## 7. Доменный срез и Golden Reference

| Файл | Роль | Что смотреть |
|---|---|---|
| `usecase/settings/pipeline.py:14-55` | ВЕСЬ объект правки №1 | заменить тело `status()`: диск (:35-44) уходит, текст :46-51 меняется; `pause()` (:58-103) НЕ трогать |
| `api/controllers/settings/pipeline.py:17-22` | точка контракта | делегация остаётся; обновить докстринг; `:64-74` pipeline-paused — НЕ трогать |
| `api/controllers/settings/projects.py:31-75` | объект правки №2 | добавить 6 полей к элементу списка (:63-75); запрос дополнить outerjoin User по `paused_by` |
| `usecase/settings/projects.py:133-148` | объект правки №3 | после успешного `prepare_path` (:139-140) сброс path_status/checked_at/detail; правка названия (:141-142) — без сброса |
| `repository/project_queries.py:22-56` | **GR №1** источник состояний | переиспользовать как есть: один SELECT, без фильтра архива — архив отфильтровать в Python (у 4.2.2 другой потребитель) |
| `tests/backend/test_pipeline_state.py:87-150` | **GR №2** подмена диска + счётчик | `_deny`-заглушки на os.path/os/Path, снимаются ДО ассертов; счётчик `sa.event` на `_test_db.sync_engine` (AsyncEngine событий не принимает) |
| `usecase/settings/pipeline.py:85-94` | **GR №3** подсчёт прогонов | join User по agent_id, `finished_at.is_(None)`, `is_chat_bot.is_(False)` |
| `usecase/settings/projects.py:160-224` | GR паузы проекта | `set_paused` — кто пишет paused_at/paused_by/pause_reason (для тестов AC-4.5.2.7) |
| `api/controllers/journal/runs.py:51,72` | GR isoformat | формат времени в ответах API |
| `tests/daemon/test_project_paths_tick.py:435-455` | GR чтения пульса в тесте | `SELECT value FROM app_setting WHERE key='daemon:heartbeat'` |
| `daemon/scheduler/scheduler.py:75-81` | писатель пульса | формат значения — наивная UTC ISO с микросекундами |
| `docker-compose.yml:130-141` | порог 150 | константа backend-кода = порог healthcheck |
| `tests/conftest.py:85-133` | фикстуры | seed-проект AH жив в тестах — ассерты списков строить ПО мнемоникам, не по длине списка |

## 8. Решения дизайна (где СТ молчит — зафиксировано здесь)

1. **Разложение запросов (НФТ ≤6):** (1) app_setting одним запросом
   `key IN ('daemon.paused','daemon:heartbeat','daemon.stop_grace_seconds')`;
   (2) счёт активных подключений; (3) снапшот проектов `project_conveyor_states` (AH-281,
   без фильтра архива — фильтр в Python); (4) активные/останавливающиеся прогоны одним
   SELECT с двумя агрегатами (count и count по `stop_requested_at IS NOT NULL` при
   `finished_at IS NULL`, join User не-чат); (5) `stopping` по проектам — GROUP BY
   `task.project_id` по незавершённым не-чат прогонам с запросом остановки. Итого 5 ≤ 6.
2. **Парсинг пульса:** значение — наивная UTC ISO-строка (to_char US). `dt.datetime.
   fromisoformat`; наивное → UTC; `alive = age ≤ 150 c`; отсутствие → False (п.11);
   ValueError → False без ошибки (п.12). Порог — константа `150` рядом с расчётом
   (порог healthcheck, docker-compose.yml:139).
3. **stopGraceSeconds при отсутствии/мусоре ключа:** СТ фиксирует только «0 → 0».
   Демон (AH-286, `daemon/config.py::stop_grace_seconds`) трактует отсутствие/нечисловое/
   отрицательное как дефолт 180 — API показывает ЭФФЕКТИВНОЕ значение параметра демона,
   поэтому backend повторяет ту же арифметику локальной константой 180 (импорт из
   `daemon/` недопустим: backend-образ не содержит daemon-код). 0 → 0 (AC-4.5.2.9).
4. **Чистые функции — в домен:** парсинг пульса → alive и парсинг grace — чистые функции
   в `domain/pipeline_state.py` (рядом с расчётом 4.1.2, тот же конвейер; юнит-тесты без
   БД). Модульный докстринг дополняется: состояние конвейера = проекты + демон.
5. **Запросы и сборка ответа — в usecase** (`usecase/settings/pipeline.py::status`), как
   сейчас: `pause()` уже делает свои запросы в usecase; `project_conveyor_states`
   переиспользуется импортом. Массив `projects` — сортировка по мнемонике на Python
   (в снапшоте AH-281 ORDER BY нет).
6. **Предупреждения:** `no_active_connection` — прежние level/message/goto
   (`warn` / «ИИ-провайдер не подключён: агенты конвейера не запустятся» /
   `#settings/providers`) + `kind`; пути — `danger` / «Путь проекта <мнем> недоступен» /
   `#settings/projects` + `project` + `techDetail` (path_detail может быть NULL → null).
7. **/projects:** один запрос `select(Project, User.name).outerjoin(User, User.id ==
   Project.paused_by).order_by(Project.mnemonic)` — второй запрос открытых задач
   остаётся; архивные в списке остаются (перечень ВСЕХ проектов — СТ §4.5.2.5).
8. **Сброс пути:** только после успешного `prepare_path` (отказ правки не трогает
   состояние); сброс `path_status='unknown'`, `path_checked_at=None`, `path_detail=None`
   — до следующего тика демона (пишет 4.2.1, `daemon/path_check.py`).
9. **Фронт и Eve не трогаются:** клиент дженерик (client.ts:218-219), Eve читает
   daemon.paused напрямую (eve_agent.py:196) — состав ответа расширяется аддитивно.
10. **Миграций нет** (0025 всё дал), CHANGELOG.md — запись по образцу соседних разделов.

## 9. Конвенции, проверки, стенд

- Гейт прогона/пуша (`.githooks/pre-push`): `ruff check ai-harness`, `ruff format
  --check ai-harness`, `scripts/check_file_length.py` (≤800), `pytest tests`
  (TEST_DATABASE_URL; канон среды — `ai-harness/.harness/stand.json`, прогон из каталога
  `ai-harness`, alembic script_location относительный).
- Среда тестов из контейнера агента (прецедент AH-281 qa_report):
  `TEST_DATABASE_URL=postgresql+asyncpg://harness:harness@host.docker.internal:5433/ai_harness_test`.
- Новые тесты — `tests/backend/test_pipeline_status.py`; чужие тесты не трогать.
- Коммиты: `feat(api): … (AH-285, СТ FNR_17 §4.5.2)`; осмысленные, без merge/смены веток.
- **stand.json:** манифест — `ai-harness/.harness/stand.json`, git-ignored, живёт в
  ОСНОВНОМ чекауте (в worktree отсутствует; править по прецеденту AH-291/AH-299 — их
  описания уже в манифесте). Эндпоинты меняют состав ответа → пункт «Актуализировать
  .harness/stand.json при изменении портов/эндпоинтов/схем» ОБЯЗАТЕЛЕН (блокирующий
  гейт cond_checklist): дополнить `backend.description` — новый состав
  `GET /pipeline-status` (daemonAlive/activeRuns/stoppingRuns/pausedProjects/
  stopGraceSeconds, warnings с kind/project/techDetail, projects вне архива) и новые
  поля `GET /projects` (isPaused/pausedAt/pausedBy/pauseReason/pathStatus/pathDetail),
  сброс состояния пути при правке проекта. Порты/схемы/сервисы не меняются —
  описательная правка.

## 10. Карта AC → чеклист

| AC | Что проверяем | Пункты чеклиста |
|---|---|---|
| AC-4.5.2.1 | missing → project_path_unavailable с mnemonic+techDetail; ФС не трогается | 1, 2 |
| AC-4.5.2.2 | no_active_connection; оба одновременно | 1, 2 |
| AC-4.5.2.3 | пульс: свежий/старше 150/нет/повреждён | 2, 3 |
| AC-4.5.2.4 | activeRuns/stoppingRuns; чат-боты не считаются; stopping по проектам | 3 |
| AC-4.5.2.5 | только не-архивные в projects/предупреждениях | 3 |
| AC-4.5.2.6 | смена пути → unknown+очистка; правка названия не трогает | 6 |
| AC-4.5.2.7 | новые поля /projects; пауза: время/автор/причина | 5 |
| AC-4.5.2.8 | /pipeline-paused прежний ответ | 7 |
| AC-4.5.2.9 | stopGraceSeconds из базы; 0 → 0 | 2 |
| AC-4.5.2.10 | НФТ: ≤6 запросов на 20 проектах; ≤200 мс на 5/100 | 4 |

## 11. Риски

1. **НФТ-замер ≤200 мс — потенц. флак:** замерять вызов `status()` (БД-работа) после
   прогревочного вызова; 100 прогонов — прямые INSERT (уникальность активных прогонов
   `(task_id, agent_id)` — 100 задач × 1 агент).
2. **Seed-проект AH в тестовой базе:** ассерты списков — по мнемоникам созданных
   проектов (AH не удалять: TRUNCATE его не чистит, conftest.py:85-93).
3. **AH-286 не слита:** `stop_requested_at` в тестах пишется прямо в базу (как в
   daemon-тестах AH-282); после merge AH-286 конфликтов не ожидается — файлы разные.
4. **Коллизия имён `projects`:** поле ответа pipeline-status и эндпоинт /projects —
   разные вещи; «вне архива» (AC-4.5.2.5) относится только к полю ответа (§2 п.9).
