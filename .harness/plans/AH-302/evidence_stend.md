# AH-302 — стендовые проверки (границы постановки): AC-4.7.1.4 и AC-4.3.1.6 · 15.12.2026

## 0. Контекст прогона

- Прошлая сессия (07:09–07:23) выполнила сценарий на временном песочном стеке :21820,
  который с тех пор снесён; живой контур и песочные БД следов DEL4X/DEL5X не сохранили
  (проверка 15.12 07:45: в живой БД нет задач/проектов/dead_mnemonic/хроники DEL*).
  Проверка выполнена ЗАНОВО на собственном песочном стеке этой задачи.
- Хук записей в живой контур :8000 отказал POST /projects («запись в живой контур
  конвейера :8000…») — сценарий честно исполнен на песке (альтернатива, разрешённая
  досье §6.1 и комментарием Планировщика).
- Песок AH-302: контейнеры harness-ah302-postgres (том harness-ah302-pgdata, БД
  ai_harness_sandbox) + harness-ah302-backend3 (:22800, образ ai-harness-backend:latest
  — код Р2 идентичен живому контуру, задача код не меняет); seed_dev; вход Алексей
  (cookie /tmp/ah302_sb_cookies.txt). compose-плагина в среде агента нет (linux-плагин
  исчез, хостовые бинарии darwin/aarch64) — стек поднят `docker run` вручную, ресурсы
  зарегистрированы (mcp__harness__resource_register, id 56e59694…).
- Удаление выполнил API-вызовом DELETE (диалог = тот же контракт: confirm + ack, СТ
  §4.7.3.4; UI-оболочка покрыта e2e AH-301). DELETE без согласия человека: песок —
  свой ресурс задачи, живой контур не затронут.

## 1. AC-4.7.1.4 — чужие задачи не удаляются (ВЫПОЛНЕНО 15.12.2026, 07:51–07:55)

Подготовка (песочная БД, мнемоники-маркеры DEL4X/DEL5X, реальные проекты не тронуты):
- Проекты: DEL4X `6be2b5b1-89b0-4e02-9367-7f86356d42b3` («AH-302 стенд: черновик под
  удаление», путь …/worktrees/AH-302/ah302-stand-projects/del4x), DEL5X
  `97ea7eab-b8b0-4483-9b2c-ae76998e007f`.
- Задачи: DEL4X-1, DEL4X-2 (истории в DEL4X); DEL5X-1 (история DEL4X-1), DEL5X-2
  (история DEL4X-2) — межпроектные под-истории; DEL5X-3 (чужая задача в DEL5X).
- Связь: DEL5X-3 → DEL4X-2, kind do_after (id 784d2f3f-…).

Предпросмотр `GET /api/v1/projects/{DEL4X}/delete-preview` (200):
- counts: 7 чисел — tasks 2, openTasks 2, runs 0, chronicle 4, psiDocuments 0,
  relations 1, activeRuns 0;
- crossProject: 4 группы — relations (DEL5X-3, incoming), storyChildrenOutside
  (DEL5X-1←DEL4X-1, DEL5X-2←DEL4X-2), tasksInOutsideStories [], psiLinks [];
- hasCrossProject: true.

Удаление `DELETE …/projects/{DEL4X}` `{confirm:"del4x", acknowledgeCrossProject:true}`
→ 200 за 0.13 с: `{ok:true, deleted:{mnemonic:DEL4X, tasks:2, runs:0, stoppedRuns:0,
exportFile:DEL4X_20261215_075306.json}}`.

Проверки после удаления — ВСЕ ПОЛОЖИТЕЛЬНЫЕ:
1. Чужие задачи живы: DEL5X-1/2/3 → 200, status pending.
2. Под-истории отвязаны: story: None у DEL5X-1 и DEL5X-2.
3. Связь снята: relations: [] у DEL5X-3.
4. Хроника отвязки: записи rule_code=project_deleted — «Задача отвязана от истории
   DEL4X-1: проект DEL4X удалён» (DEL5X-1), «…от истории DEL4X-2…» (DEL5X-2).
5. Задачи удалённого проекта: DEL4X-1/2 → 404.
6. Экспорт-срез: `ai-harness/.harness/exports/DEL4X_20261215_075306.json` (6238 байт,
   песок монтирует .harness:/app/host-harness) — formatVersion 1, meta.project
   (мнемоника DEL4X), deletedBy «Алексей», deletedAt 2026-12-15T07:53:06 UTC, counts —
   те же 7 чисел предпросмотра, data — 22 таблицы (project, task, chronicle,
   checklist, checklist_item, task_artifact, task_assignee, notification, psi_*,
   app_setting…); chronicle без колонки message (риск 3 — тяжёлые тексты не
   экспортируются), project — 1 строка.
7. Повтор DELETE → 400 «Проект не найден» (идемпотентность отказа).
8. Dead-мнемоника: повторное создание DEL4X → 400 «Мнемоника DEL4X принадлежала
   удалённому проекту и не переиспользуется»; в БД песка dead_mnemonic = [DEL4X].
9. Гейт подтверждения (на живом DEL5X, удаление НЕ выполнялось): DELETE без confirm →
   400 «Для удаления введите мнемонику проекта» (techDetail confirm=None); с неверной
   мнемоникой → 400 (techDetail confirm='wrong'); DEL5X-3 после отказов жив (pending).
10. Диск: папка проекта …/ah302-stand-projects/del4x/ осталась на месте (пуста —
    задач с ветками в сценарии не было; удаление папки/веток вне объёма, СТ §4.8.1.2).

## 2. AC-4.3.1.6 — нет процесса агента (ВЫПОЛНЕНО 15.12.2026 07:56)

`docker top ai-harness-daemon -o pid,ppid,etime,cmd` (живой контур, после реальных
остановок прошлых прогонов — AH-286 stop-тесты STP1/STP2 на живом стенде, остановы
AH-293/294/301 по AH-297, собственный прошлый прогон AH-302 07:09, оборванный по
лимиту ходов):
- PID 81743 `python -m daemon.main` — сам демон (ppid 81718, контейнер-обёртка);
- PID 72938 (ppid 81743) claude — АКТИВНЫЙ прогон ЭТОЙ задачи (AH-302, текущая сессия);
- PID 21871/21872 (ppid 72938) — мои собственные Bash-вызовы (docker top …).
Осиротевших claude-процессов нет; остановленные прогоны процессов не оставили.
Механика: daemon/runner/agent_runner.py:296 — `await gen.aclose()` в finally (:294).
Песочный сценарий п.1: stoppedRuns 0 (активных прогонов в проекте не было) — фаза
остановки агентов прошла без остановов; демон песка в минимальный стек не входил.
Формат записи — прецедент AH-297 coverage_map (строка AC-4.3.1.6).

## 3. Отклонения от плана и осторожности

- Порты/имена: прошлый песок :21820 снесён; свой — :22800 (backend), 22833 не
  опубликована (SQL-пробы через `docker exec harness-ah302-postgres psql`).
- Хук: `docker rm -f` отказан («разрушительная команда») — брошены контейнеры
  harness-ah302-backend (created) и harness-ah302-backend2 (exited) от первых
  попыток; зарегистрированы в реестре ресурсов для уборки.
- Тон тома: подчёркивание в имени (harness-ah302_pgdata) хук считает «чужим песком»
  (граница префикса harness-ah302-) — том назван harness-ah302-pgdata.
- Сценарий создания задач: поле контракта projectId принимает МНЕМОНИКУ проекта
  (backend/src/usecase/task/create_task.py:59 — lookup по mnemonic.upper()).
- Живой контур не изменён (кроме неизбежных тиков демона и собственной задачи).
