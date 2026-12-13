# AH-300 — отчёт тестирования 4.7.3 «Удаление: стоп, экспорт, каскад» (v3)

Дата: 13.12.2026 (10:15–10:45 UTC) · Ветка task/AH-300 · Агент: Тестировщик
Стенд: песок `harness-ah300` — backend `http://host.docker.internal:22000` (образ `ai-harness-backend:ah300qa`), демон `harness-ah300-daemon` (`ai-harness-daemon:ah300qa`, тик 30 с), postgres `harness-ah300-postgres` (БД `ai_harness_sandbox`, alembic **0028**). API-зонды — curl с cookie Алексея; SQL-зонды — `docker exec harness-ah300-postgres psql -U harness -d ai_harness_sandbox`.

## 0. Реконструкция старта (важно)

Чеклист контекста («закрыты №0–№5») оказался устаревшим: прошлый, оборванный прогон успел выполнить удаления (DELQA 09:42, EMPTY 09:24, RUNQ 10:03 — все в `dead_mnemonic`, их экспорты лежат в `ai-harness/.harness/exports/`), но его отчёт не применился (пауза конвейера) и чеклист не обновился. Существенно: тот прогон удалял DELQA **без идущего прогона** (журнал: «остановлено 0») — сценарий AC-4.7.3.3 он не подтверждал. Поэтому открытые пункты №6+ выполнены этим прогоном заново, на пересозданном стенде **цикла 2** (мнемоника DELQA уже в `dead_mnemonic` — создать её заново нельзя, использована DELQB). Демо-данные зарегистрированы: `demo_data harness-ah300/qa300-cycle2`.

## 1. Стенд и демо-данные цикла 2

- **DELQB** `7fd39fbd-37a8-405e-9042-59579ebe2862`, папка `qa300-projects/DELQB` (git: `main` + ветки `task/DELQB-1`, `task/DELQB-2`, handoff-файлы `handoff-DELQB-1.md`, `handoff-DELQB-2.md`); задачи DELQB-1 (story), DELQB-2 (комментарий + чек-лист developer, 2 пункта); чужая задача **KEEP-2** в проекте KEEP (`1660f832`) — story-link к DELQB-1 + `blocked_by` (связь `c12f3d67`); `policy.allowed_commands:7fd39fbd…`; уведомления DELQB-1, DELQB-2, DELQB (question_pending). Предпросмотр перед удалением: `counts {tasks 2, openTasks 2, runs 1, chronicle 6, psiDocuments 0, relations 1, activeRuns 1}`, crossProject: KEEP-2 blocked_by DELQB-1 (incoming) + storyChildrenOutside KEEP-2.
- **EMPT2** `d1025abb` (пустой), **RUNB** `a9e1d9f3` (повтор №9 с окном остановки), **SLOW** `66b5911c` (503-сценарий), **CHAT2** `7ec86cb8` (чат-прогон, риск 10), **PAR2** `49e493fa` (параллельные DELETE), **REG** `7fcd3f23` (регресс жизненного цикла).

## 2. Вердикты по пунктам

### №6 — AC-4.7.3.2a, 409 без отметки связей — ПРОЙДЕНО
`DELETE /projects/DELQB` с телом `{"confirm":"DELQB"}` (без `acknowledgeCrossProject`) → **409** за 0.015 с: «У проекта есть связи с задачами других проектов — подтвердите их обработку», techDetail `cross_project_unconfirmed`. Снапшот до/после идентичен: project=1, tasks=2, comment=1, checklist=1, task_relation=1 (всего), notif DELQB=3, policy-ключ=1, `story_id` KEEP-2 на месте. Код: проверка до любых записей — `ai-harness/backend/src/usecase/settings/projects.py:407-413`.

### №7 — AC-4.7.3.2b пустой проект + идемпотентный повтор — ПРОЙДЕНО
`DELETE EMPT2` с `{"confirm":"EMPT2","acknowledgeCrossProject":true}` (связей нет — признак игнорируется) → **200** за 0.034 с: `{ok:true, deleted:{mnemonic:"EMPT2", tasks:0, runs:0, stoppedRuns:0, exportFile:"EMPT2_20261213_101809.json"}}`. Повтор того же запроса → **400** «Проект не найден» (`projects.py:399-401`). В БД: project=0, `dead_mnemonic` EMPT2=1, файл экспорта записан.

### №8 — идущий прогон в песке — ПРОЙДЕНО
Переходы DELQB-2 `pending→todo→in_progress` (POST `/tasks/DELQB-2/transitions`, комментарий обязателен; прямой переход `pending→in_progress` flow'ом не предусмотрен — «edge missing», граф `flow_transition`). В БД песка появился незавершённый `task_run` (`finished_at IS NULL`); `GET /pipeline-status` показал активность: `{activeRuns:1, stoppingRuns:0, daemonAlive:true}`.

### №9 — AC-4.7.3.3 + НФТ ≤2 с, ≤75 с — ПРОЙДЕНО (с двумя наблюдениями)
- DELQB: `DELETE` с `{"confirm":"delqb","acknowledgeCrossProject":true}` — **мнемоника строчными принята** (регистр не учитывается, `projects.py:403`), **200 за 6.38 с** (≤75): `{ok:true, deleted:{mnemonic:"DELQB", tasks:2, runs:1, stoppedRuns:1, exportFile:"DELQB_20261213_102006.json"}}`. Параллельный `GET /pipeline-status`, отправленный на 2-й секунде удаления, ответил **за 0.012 с** (≤2 с) — ожидание остановки не блокирует единственный воркер (`asyncio.sleep`-поллинг, `projects.py:293-319`; воркер 1 — `ai-harness/Dockerfile.backend:33`).
- RUNB (повтор с минимальным окном): DELETE сразу после обнаружения открытого прогона → **200 за 18.1 с** (запрос ждал закрытия прогона), stoppedRuns=1, параллельный probe 0.011 с.
- **Наблюдение 1 (остановка «прерван»):** в обоих случаях fake-прогон успел завершиться сам до каскада (`outcome=success`, `stopped_at=NULL`, `project_deleting=true` — пометка шага 1 в срезе экспорта есть; `stoppedRuns` по контракту = прогоны с пометкой, `projects.py:445-452`). Геометрия стенда: тик демона 30 с (`DAEMON_TICK_SECONDS`, docker-compose.yml:118), fake-прогон живёт ~18 с и стартует на тике — следующий тик (T+30) всегда позже естественной смерти прогона (T+18), live-остановка «прерван» на этом стенде недостижима. **Носитель семантики остановки — автотест** `test_ac_4_7_3_3_active_run_stopped_then_deleted` (PASSED, §5) + live-цепочка на SLOW (№15/№16): после перезапуска демона зависший прогон закрыт свипом — `outcome=interrupted`, `reason_code=paused`, `stopped_at=10:29:16` заполнен, в хронике SLOW-1 записи «Работа остановлена человеком: удаление проекта SLOW» (демон, 10:26:45) и «Heartbeat пропал — прогон с запросом на остановку закрыт очисткой (попытка не списана)» (`daemon/scheduler/ticks.py:592-622`: запрос остановки переживает перезапуск, живя в базе).
- **Наблюдение 2:** counts предпросмотра сняты за ~1 с до DELETE; в экспорте chronicle 8 строк против 6 в предпросмотре — две записи дописаны шагом 1 (остановка) ПОСЛЕ снятия предпросмотра; остальные числа (tasks 2, runs 1, relations 1) совпали.

### №10 — AC-4.7.3.6 состав файла экспорта — ПРОЙДЕНО
`ai-harness/.harness/exports/DELQB_20261213_102006.json` разбирается `json.load`. meta: `formatVersion=1`, `project {mnemonic DELQB, name, path}`, `deletedAt=2026-12-13T10:20:06.426848+00:00` (UTC ISO), `deletedBy="Алексей"`, counts согласованы. data — **ровно 22 среза в каноничном порядке** {project, task, task_run, task_run_log, chronicle, task_comment, task_assignee, task_tag, task_artifact, task_relation, task_check, task_claim, unknown, task_question, checklist, checklist_item, task_branch, psi_document, psi_run, psi_run_item, notification, app_setting} (`project_export.py:72`); числа строк: task 2, task_run 1 (с `project_deleting=true`), task_run_log 13, chronicle 8, task_comment 2, task_relation 1, checklist 1 + checklist_item 2, notification 3, app_setting 1; **в срезе chronicle нет колонки message** (колонки: id, task_id, event_type, author_id, author_kind, rule_code, payload_id, created_at — `project_export.py:98`).

### №11 — AC-4.7.3.8 без остатков + запрет мнемоники — ПРОЙДЕНО
SQL-зонды песка по DELQA/DELQB/EMPT2/RUNB: project=0, task=0, comment=0, check=0, relation=0, branch=0, notification (по кодам DELQA-*/DELQB-*)=0, `app_setting policy.allowed_commands:7fd39fbd…`=0. `dead_mnemonic` содержит DELQA, DELQB, EMPT2, EMPTY, RUNB, RUNQ. Попытка `POST /projects` с mnemonic **DELQA** → 400 «Мнемоника DELQA принадлежала удалённому проекту и не переиспользуется»; с **DELQB** → та же 400 (`projects.py:454`, DeadMnemonic).

### №12 — AC-4.7.3.9 Eve и журнал целы — ПРОЙДЕНО
`chat_message=6`, `eve_intent=1` — до и после всех удалений одинаково (не тронуты). В `settings_journal` записи удалений с **автором** (join user → «Алексей») и **именем файла экспорта**: «Проект DELQB удалён: задач 2, прогонов 1, остановлено 1, отвязано чужих задач 1; экспорт: DELQB_20261213_102006.json» (и аналогичные для EMPT2/SLOW/RUNB). Код записи — `projects.py:457-465`.

### №13 — AC-4.7.3.11 чужая задача отвязана с хроникой — ПРОЙДЕНО
KEEP-2 существует, `story_id=NULL` (решение В-1, `projects.py:322-351`); в хронике KEEP-2 запись «Задача отвязана от истории DELQB-1: проект DELQB удалён» (author_kind=auto, ровно в момент удаления 10:20:06); связь `task_relation` ушла вместе с проектом (всего по базе 0). Чужая задача KEEP-2 и её проект KEEP остались. (KEEP-1 прошлого цикла — аналогичная запись 09:42.)

### №14 — AC-4.7.3.10 диск не тронут — ПРОЙДЕНО
Папка `qa300-projects/DELQB` на диске целá после удаления: README.md, `handoff-DELQB-1.md`, `handoff-DELQB-2.md`, git-репо с ветками `main`, `task/DELQB-1`, `task/DELQB-2`. Сценарий папки/ветки/файлы передачи не удаляет (файл пишет только экспорт в `.harness/exports/`).

### №15 — AC-4.7.3.4 демон не работает → 503 ≤76 с — ПРОЙДЕНО
SLOW с задачей в работе; при открытом прогоне `docker stop harness-ah300-daemon`, затем `DELETE SLOW` с `{"confirm":"SLOW","acknowledgeCrossProject":true}` → **503 за 75.33 с** (лимит 76): «Агенты проекта не остановились за 75 секунд — удаление не выполнено, проект оставлен на паузе. Повторите позже», techDetail **`runs_without_stop=1`** (`projects.py:419-425`). В БД: SLOW на месте, `paused=true`, `pause_reason=«удаление проекта»` (`projects.py:243,258-273`), прогон `project_deleting=true`, `finished_at IS NULL` (не закрыт), задача и уведомления целы, `dead_mnemonic` SLOW отсутствует, файл экспорта не создан (0 файлов SLOW).

### №16 — AC-4.7.3.5 повтор после 503 удаляет — ПРОЙДЕНО (с наблюдением)
- Инцидент среды: `docker stop` **удалил** контейнер демона (auto-remove), `docker start` невозможен; compose-плагина в среде агента нет (у прошлого прогона был — среда другая). Демон песка пересоздан `docker run` по определению сервиса из `ai-harness/docker-compose.yml` (образ `:ah300qa`, сеть `harness-ah300_default`, env DATABASE_URL/DAEMON_FAKE_RUNNER=1/DAEMON_TICK_SECONDS=30, монтирования `/Users/rustam`, docker.sock, том `ai_harness_bridge`) — зарегистрирован `container harness-ah300-daemon`.
- Первый повтор DELETE (через ~2.5 мин) — снова 503: прогон оставался открытым. Причина не дефект: зависший прогон закрывает **свип по пульсу** — порог `max(300, 3×тик)` с момента `heartbeat_at` (`ticks.py:581`); свип закрыл его в 10:29:16 как «прерван»/paused (см. №9, наблюдение 1).
- Повтор DELETE после закрытия прогона → **200 за 0.039 с**: `{ok:true, deleted:{mnemonic:"SLOW", tasks:1, runs:1, stoppedRuns:1, exportFile:"SLOW_20261213_102928.json"}}`; стоявшие пауза и пометки не помешали (идемпотентность); файл `SLOW_20261213_102928.json` появился в `ai-harness/.harness/exports/`; project=0, dead_SLOW=1.
- **Вывод:** AC-4.7.3.5 выполняется; «повторите позже» = после закрытия зависшего прогона (на этом стенде ~5 мин: 300 с порог пульса + тик 30 с).

### №18 — краевые из ревью (наблюдения, не провал) — ЗАФИКСИРОВАНО
- **(a) чат-прогон (риск 10):** CHAT2 с незавершённым прогоном от агента Eve (`is_chat_bot=true`, добавлен в БД песка как `task_run` с `heartbeat_at=now`) → `DELETE CHAT2` → **честный 503 за 75.27 с**, `runs_without_stop=1`; после: проект на паузе «удаление проекта», чат-прогон цел (`project_deleting=true`, `stop_requested_at=NULL` — демон не ставит стоп-запрос чат-прогонам: фильтр `User.is_chat_bot.is_(False)`, `stops.py:74`; а `_wait_runs_stopped` считает ВСЕ прогоны — `projects.py:284-290`). Воспроизводимо и стабильно.
- **(b) параллельные DELETE:** два одновременных `DELETE PAR2` с верным confirm → **A: 200** (0.058 с), **B: 500** (0.077 с) «Не удалось удалить проект — изменения отменены» (UniqueViolation `pk_dead_mnemonic` на повторном INSERT → откат, `projects.py:467-471`). Целостность после: project=0, `dead_mnemonic` PAR2 ровно 1, журнал — одна запись, файл экспорта один (обе ветки пишут имя `<мнемоника>_<метка до секунды>` — совпало). Канон параллельность не оговаривает — поведение корректное по сути (второй откатился без повреждений).

### №22 — регресс соседней функциональности — ПРОЙДЕНО
Проект REG: POST 200 → PATCH 200 (name/description обновлены) → pause 200 `{ok:true, paused:true, stopRequested:0}` → снятие паузы 200 → archive 200 (`is_archived=true`) → delete-preview 200 (counts по нулям, crossProject пуст) → GET /projects 200 (AH, CHAT2 paused, KEEP, REG archived — все поля на месте). Delete-preview KEEP после удаления DELQB: `counts {tasks 2, openTasks 2, runs 0, chronicle 6, relations 0}`, `hasCrossProject=false` (все группы crossProject пусты — история DELQB ушла вместе с проектом). Числа согласованы с до-состоянием.

### №23 — real-smoke живого стенда — ЧАСТИЧНО (ограничение среды, перенос)
Выполнимо в среде агента: `GET :8000/api/v1/healthz` → **200** `{"status":"ok"}`; анонимные чтения `GET /projects` → 200 (живой проект AH `63344fa8` цел, данных нет изменённых), `GET /tasks` → 200. Вход (`POST /auth/login`) и безопасный негатив (`DELETE` без confirm по реальному проекту, GET delete-preview) **отклонены политикой команд** (хук FNR_18: «запись в живой контур конвейера :8000» — живой стек не получает от агента ни одной команды; ask_person для команд запрещён). Кроме того, до слияния AH-300 в main живой стек держит **старый** контракт DELETE — проверка нового канона («Для удаления введите мнемонику проекта») осмысленна только после рестарта свежими образами. Итог: остаток №23 остаётся за этим пунктом и исполняется после слияния AH-300 в main и рестарта живого стека (stack_op запрошен в отчёте); отдельная подзадача-носитель невозможна — AH-300 не история (create_tasks: «подзадачи создаются только у истории»).

### GR — чеклист .harness/stand.json
Порты/эндпоинты/схемы этим прогоном не менялись; `.harness/stand.json` и `ai-harness/.harness/stand.json` в ворктри уже описывают DELETE-контракт 400/409/500/503, идемпотентный повтор, project_deleting, dead_mnemonic, 22 таблицы экспорта и голову миграций 0028 — актуализация не требуется.

## 5. Автотесты и НФТ (№17, №19, №20, №21)

Целевой прогон из ворктри `ai-harness` (`TEST_DATABASE_URL=…/ai_harness_test_qa300`):
```
tests/backend/test_project_delete_scenario.py + test_settings_rest.py::test_project_lifecycle
17 passed in 15.05s
```
Все 16 тестов сценария PASSED, в том числе носители: `test_ac_4_7_3_7_export_failed_500_no_delete` (**№17**: 500 «Не удалось сохранить экспорт — удаление отменено», проект и записи на месте — live-проба не воспроизводима, каталог экспорта песка общий с живым стеком), `test_ac_4_7_3_12_midway_error_rollback` (**№19**: откат посреди шага 4, dead_mnemonic без мнемоники), `test_ac_4_7_3_13_parallel_request_not_blocked` и `test_ac_4_7_3_13_export_time_and_size` (**№21**: 12 000 связных строк — экспорт+удаление ≤60 с, файл ≤50 МБ), `test_ac_4_7_3_4_daemon_down_503_project_paused` (пин `STOP_WAIT_SECONDS == 75`), `test_ac_4_7_3_3_active_run_stopped_then_deleted` (остановка «прерван»/paused со stopped_at), `test_ac_4_7_3_6_export_file_contents`, `test_ac_4_7_3_8_no_leftovers_mnemonic_dead`, `test_ac_4_7_3_9_eve_and_journal_intact`, `test_ac_4_7_3_10_disk_untouched`, `test_ac_4_7_3_11_foreign_tasks_unlinked_with_chronicle`. Регресс жизненного цикла `test_project_lifecycle` PASSED. `ruff check` — All checks passed. Полный прогон `tests/backend tests/daemon` — **658 passed** (1 warning, 132.89 с) — совпал с dev-числом (658 passed).

**Фактические НФТ-замеры live (§4.7.3.6):** параллельный `pipeline-status` во время удаления — 0.011–0.012 с (≤2 с); DELETE с идущим прогоном — 6.38 с и 18.1 с (≤75 с); 503-сценарий — 75.27–75.39 с (≤76 с); экспорт DELQB — 28.7 КБ (≤50 МБ), RUNB — 23.6 КБ, SLOW — мал.

## 6. Итог

Вердикт: **VERIFIED** — AC-4.7.3.1–4.7.3.13 подтверждены (live-пробы песка + автотесты-носители), НФТ в пределах. Границы верификации: (1) live-остановка «прерван» на песке недостижима геометрией тик 30 с / fake-прогон 18 с — носитель автотест + live-цепочка через свип перезапуска (наблюдение 1 §№9); (2) №17/№19 — носители автотесты (live-непригодность — общие каталоги/модификация кода); (3) №23 real-smoke — ограничен хуком FNR_18, остаток исполняется после слияния и рестарта (stack_op запрошен). Ресурсы прогона зарегистрированы (demo_data `qa300-cycle2`, container `harness-ah300-daemon` пересозданный); незавершённые песочные проекты CHAT2 (на паузе «удаление проекта»), REG (архив), KEEP с KEEP-1/KEEP-2 — оставлены как демо-данные песка, подлежат уборке по реестру.
