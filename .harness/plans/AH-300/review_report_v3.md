# AH-300 — отчёт ревью на этапе «На ревью» (подтверждение вердикта по дельте)

Дата: 2026-12-12 · Агент: Ревьюер (`reviewer-methodology`) ·
Ветка task/AH-300, HEAD 0280b60 · База: main ·
**Вердикт: APPROVED — подтверждён** (blocking — 0; advisory — 5 nit из
review_report v1, один из них закрыт с момента v1)

## 1. Объём этого прогона

Задача пришла на «На ревью» после прицельного перепрогона разработчика
(dev_report v3) и повторной подготовки к ревью (review_prep_report_v2_recheck).
Полное ревью НЕ повторялось: чек-лист ревьюера закрыт (19/19), вердикт v1 —
APPROVED, blocking 0. Объём этого прогона — как предложен подготовкой:

1. дельта ветки с HEAD ревью 1ed38a6 — нет ли кодовых изменений,
   обесценивающих вердикт;
2. пункт GR — актуальность манифеста стенда `.harness/stand.json`;
3. независимые точечные проверки ключевых мест кода и носителей AC
   (моё чтение кода, observed);
4. закрытие неизвестности U-938ec4cf фактами.

## 2. Дельта с HEAD ревью — кода нет

Фактический вывод команд (ворктри, HEAD 0280b60):

```
$ git diff --stat 1ed38a6..HEAD
 .harness/plans/AH-300/dev_report_v3_rework.md      |  63 ++++++++
 .harness/plans/AH-300/qa_prep_report.md            | 205 +++++++++++++++++++++
 .harness/plans/AH-300/qa_sandbox_probe_1212.md     |  82 ++++++++++
 .../plans/AH-300/review_prep_report_v2_recheck.md  |  92 +++++++++
 4 files changed, 442 insertions(+)

$ git diff --stat 1ed38a6..HEAD -- ai-harness/ scripts/ frontend/
(пусто)
```

- После HEAD ревью (1ed38a6) два коммита — e2560c9 и 0280b60, оба только
  документы досье `.harness/plans/AH-300/*.md`. Кодовых файлов в дельте нет.
- Полный кодовый дифф `main...HEAD` — те же 5 файлов, что проверены ревью v1
  (1559 вставок / 19 удалений): `backend/src/usecase/settings/projects.py`,
  новый `backend/src/usecase/settings/project_export.py`,
  `backend/src/api/controllers/settings/projects.py`,
  новый `tests/backend/test_project_delete_scenario.py`,
  `tests/backend/test_settings_rest.py`.
- Миграций в ветке нет: `git diff main...HEAD -- ai-harness/db/migrations/`
  пуст; голова 0028 (`0028_qa_resource_stack_op.py`) унаследована из main
  (последний коммит main по файлу — 895cf47), в ветке не менялась.

Вывод: вердикт review_report v1 относится к байт-в-байт тому же коду.
Вне ворктри изменения: untracked `node_modules/` и удалённые
`.claude/commands/*.md` в рабочем дереве — к диффу ветки отношения не имеют,
не коммитились.

## 3. Пункт GR — манифест стенда актуален

- Оба манифеста — корневой `.harness/stand.json` и
  `ai-harness/.harness/stand.json` — байт-идентичны (`diff -q` пуст) и в
  ворктри, и в главном чекауте; содержат «Схема кода — голова миграций 0028»
  с сохранённой историей 0025–0027.
- DELETE-контракт §4.7.3.4 в манифестах на месте: строка
  «DELETE /api/v1/projects/{project_id}» с телом {confirm,
  acknowledgeCrossProject}, кодами 400/409/500/503 (500 — «экспорт не записан»
  и откат посреди каскада; 503 — с techDetail runs_without_stop=N), ответом с
  exportFile и пометкой «повторный запрос идемпотентен».
- Advisory 3 ревью v1 (рассинхрон голов 0027/0026) — устранён повторной
  подготовкой к ревью.

## 4. Независимые точечные проверки (моё чтение кода — observed)

Сценарий `backend/src/usecase/settings/projects.py` (шаги §4.7.3.2):

- Предел ожидания: `STOP_WAIT_SECONDS = 75` (:239); пин ассертом в автотесте
  `test_ac_4_7_3_4` (:535 тест-файла).
- Шаг 1: пауза с причиной «удаление проекта» (`DELETE_PAUSE_REASON`, :243) и
  `project_deleting` незавершённым прогонам (:280), commit ДО ожидания.
- Шаг 2: асинхронный поллинг `await asyncio.sleep` (:319); не остановились —
  503 дословно с `techDetail="runs_without_stop=N"` (:422–424).
- Шаг 3: экспорт — 22 таблицы `EXPORT_TABLES` (project_export.py:72),
  chronicle без колонки message (:98), каталог `HARNESS_EXPORTS_DIR` читается
  при вызове (:103); файл не записан — 500 «Не удалось сохранить экспорт —
  удаление отменено» без удаления (projects.py:438).
- Шаг 4: каскад одной транзакцией — отвязка чужих задач (:322), чистка
  уведомлений и ключа команд, `DeadMnemonic` (:454), журнал «Проект X удалён:
  задач N, …» с автором и именем файла (:461–464); ошибка посреди — rollback
  и 500 (:470).
- Контракт API: `ProjectDeleteIn` extra="forbid", confirm и
  acknowledgeCrossProject опциональны (controllers/settings/projects.py:172–179);
  400 «Для удаления введите мнемонику проекта» (projects.py:404); 400 «Проект
  не найден» — и при повторе после успеха (:401); 409 при связях без отметки
  (:411); ответ `{ok, deleted{mnemonic, tasks, runs, stoppedRuns, exportFile}}`
  (:472–480).

Носители AC для QA-этапа на месте (tests/backend/test_project_delete_scenario.py):
`test_ac_4_7_3_7_export_failed_500_no_delete` (:664),
`test_ac_4_7_3_12_midway_error_rollback` (:885),
`test_ac_4_7_3_13_parallel_request_not_blocked` (:921),
`test_ac_4_7_3_13_export_time_and_size` (:944).

## 5. Неизвестность U-938ec4cf — закрываю (resolved)

Факты воспроизведены моими командами в этом прогоне:

- `docker images` — образы `ai-harness-backend:ah300qa` (создан 20:08:50 UTC)
  и `ai-harness-daemon:ah300qa` (20:31:35 UTC) существуют; задокументированы
  в qa_sandbox_probe_1212.md:21–22.
- Канал compose штатный: `scripts/sandbox.sh` в КОРНЕ репозитория, docker
  compose `--env-file` на строках 25 (up) / 30 (down) / 35 (ps) — прошлая
  битая ссылка «ai-harness/scripts/sandbox.sh:27» исправлена в dev_report v3.
- Песок на момент этого прогона снят (контейнеров harness-ah300-* нет) — это
  штатная уборка демона; тестировщик поднимает его с п.№4 через
  `scripts/sandbox.sh up` (env-файл `ai-harness/.env.sandbox` сохранён).

## 6. Находки

**Blocking — нет.**

Advisory — наследуется из review_report v1 (5 nit), статус на текущий момент:

1. точка в конце текста 503 (projects.py:423) — остаётся nit, реализация
   следует формулировке сценария §4.7.3.2 п.6 дословно;
2. нет отдельного live-теста «повтор DELETE после успеха → 400» — забрано
   планом QA (пункт №8 чеклиста тестировщика);
3. рассинхрон голов манифестов — ЗАКРЫТ повторной подготовкой (0028 в обоих);
4. HARNESS_EXPORTS_DIR не объявлен в docker-compose.yml — остаётся nit
   (дефолт кода совпадает с монтированием), носитель — автотест п.№18;
5. опечатка в комментарии projects.py:405 «reиспользую» — остаётся nit.

## 7. Проверки и вывод

`harness_check` — проверки не настроены (passed тривиально, как и на ревью v1);
компенсировано: неизменностью кода с ревью (git diff 1ed38a6..HEAD по коду
пуст), зелёным прогоном v1 (17 passed) и моими точечными проверками кода.

**Вердикт APPROVED подтверждён** — реализация §4.7.3 соответствует канону,
дельта с ревью документная, манифест стенда актуален. Предлагается переход
«На ревью» → «Готово к тестированию»: live-пробы №4–№24 против изолированного
песка (образы :ah300qa собраны, env-файл и демо-данные на месте) и real-smoke
№24 после слияния в main через stack_op.
