# AH-300 — контрольная точка прогона тестирования (13.12.2026, 10:25 UTC)

Ворктри: .harness/worktrees/AH-300. Песок harness-ah300 (backend :22000, образы :ah300qa, alembic 0028).

## Фактическое состояние на старте (важно для продолжения)

- Чеклист контекста (закрыты №0–№5) УСТАРЕЛ: прошлый (оборванный) прогон выполнил удаления
  DELQA/EMPTY/RUNQ (все в dead_mnemonic песка, экспорты DELQA_20261213_094204.json,
  EMPTY_20261213_092451.json, RUNQ_20261213_100320.json в ai-harness/.harness/exports/ ворктри),
  но отчёт не применился (пауза конвейера). Живы: проект KEEP (1660f832) с задачей KEEP-1
  (story_id=NULL, отвязана записью 09:42), задача KEEP-2 создана этим прогоном.
- Прошлый прогон удалял DELQA БЕЗ идущего прогона (журнал: «остановлено 0») — сценарий
  остановки (AC-4.7.3.3) им не подтверждался.

## Демо-данные цикла 2 (созданы этим прогоном, зарегистрированы demo_data qa300-cycle2)

- DELQB 7fd39fbd-37a8-405e-9042-59579ebe2862 (папка qa300-projects/DELQB: git main + ветки
  task/DELQB-1, task/DELQB-2, handoff-DELQB-1/2.md) — задачи DELQB-1 (story), DELQB-2
  (comment + checklist developer 2 items), KEEP-2 в проекте KEEP (story-link → DELQB-1 +
  blocked_by, id связи c12f3d67), policy.allowed_commands:7fd39fbd, уведомления DELQB-1/2 +
  DELQB (question_pending). — УДАЛЁН 10:20:06 (см. №9/№10).
- EMPT2 d1025abb (пустой) — удалён 10:18:09 (№7).
- RUNB a9e1d9f3 (повтор №9 с окном остановки) — удалён 10:21:36.

## Выполнено и подтверждено

- №6: DELETE DELQB confirm="DELQB" без ack → 409 «У проекта есть связи с задачами других
  проектов — подтвердите их обработку» (techDetail=cross_project_unconfirmed), 0.015 с;
  снапшот до/после неизменен (project=1, tasks=2, comment=1, checklist=1, relation=1,
  notif=3, policy=1, story_id KEEP-2 на месте). ЗАКРЫТ.
- №7: DELETE EMPT2 с confirm + ack=true → 200 {ok:true, deleted:{mnemonic:"EMPT2", tasks:0,
  runs:0, stoppedRuns:0, exportFile:"EMPT2_20261213_101809.json"}}; повтор → 400 «Проект
  не найден»; dead_mnemonic EMPT2. ЗАКРЫТ.
- №8: DELQB-2 pending→todo→in_progress (переход pending→in_progress НЕ предусмотрен flow —
  только через todo); открытый task_run в БД песка (finished_at IS NULL);
  pipeline-status activeRuns=1. ЗАКРЫТ.
- №9: DELETE DELQB confirm="delqb" (строчными) + ack=true → 200 за 6.38 с, тело
  {ok:true, deleted:{mnemonic:"DELQB", tasks:2, runs:1, stoppedRuns:1,
  exportFile:"DELQB_20261213_102006.json"}}; параллельный GET pipeline-status на 2-й секунде
  — 200 за 0.012 с (≤2 с, воркер не заблокирован). Повтор на RUNB: DELETE сразу после
  обнаружения открытого прогона → 200 за 18.1 с (ждёт закрытия), stoppedRuns=1, probe
  0.011 с. ЗАКРЫТ (с оговоркой ниже).
- №10: экспорт DELQB_20261213_102006.json — JSON разбирается; meta.formatVersion=1,
  meta.project DELQB, deletedAt 2026-12-13T10:20:06.426848+00:00 (UTC ISO),
  deletedBy="Алексей"; 22 среза в каноничном порядке (project, task, task_run, task_run_log,
  chronicle, task_comment, task_assignee, task_tag, task_artifact, task_relation, task_check,
  task_claim, unknown, task_question, checklist, checklist_item, task_branch, psi_document,
  psi_run, psi_run_item, notification, app_setting); числа строк: task 2, task_run 1,
  task_relation 1, checklist 1 + checklist_item 2, notification 3, app_setting 1,
  chronicle 8, task_comment 2; chronicle БЕЗ колонки message (колонки: author_id,
  author_kind, created_at, event_type, id, payload_id, rule_code, task_id). ЗАКРЫТ
  (оговорка: counts.chronicle предпросмотра 6 → в экспорте 8: две записи дописаны ШАГОМ 1
  удаления (остановка) ПОСЛЕ снятия предпросмотра; runs 1 ↔ 1, activeRuns 1 ↔ 0 — прогон
  закрылся во время удаления).
- Важные наблюдения для отчёта:
  1) Тик песочного демона 30 с (DAEMON_TICK_SECONDS=30, docker-compose.yml:118),
     fake-прогон живёт ~18 с и стартует на тике → следующий тик (T+30) всегда позже смерти
     прогона (T+18): live-остановка «прерван» (stopped_at/reason) на этом стенде
     недостижима; оба прогона (DELQB, RUNB) завершились сами (outcome=success,
     stop_requested_at=null, stopped_at=null), пометка project_deleting=true в срезе
     экспорта есть. stoppedRuns в ответе = число прогонов с project_deleting=true
     (projects.py:445-452). Носитель проверки остановки «прерван» — автотест
     test_project_delete_scenario.py (№20).
  2) Переходы: pending→in_progress нет, только pending→todo→in_progress (flow_transition).
  3) Чек-лист PUT принимает {"lines": "<markdown-строка>"}.
  4) Семантика удаления по коду (ворктри): confirm регистронезависим projects.py:403-404,
     409 projects.py:408-413, пауза+project_deleting projects.py:258-281, 503
     projects.py:419-425, 500 экспорт projects.py:434-439, dead_mnemonic projects.py:454,
     журнал projects.py:457-465, откат projects.py:467-471, STOP_WAIT_SECONDS=75
     projects.py:239, DELETE_PAUSE_REASON projects.py:243.

## Дальше по плану (не начинал)

- №11 остатки DELQA/DELQB/EMPT2 + запрет мнемоник; №12 Eve/журнал; №13 KEEP-2 отвязка;
- №14 диск; №15/16 SLOW (503 ≤76 с → docker stop harness-ah300-daemon → повтор 200);
- №18 наблюдения (чат-прогон: имитация task_run с agent_id Eve (chat_bot=true);
  параллельные DELETE на проекте PAR2); №22 регресс жизненного цикла + delete-preview KEEP;
- №20/21 автотесты (TEST_DATABASE_URL=postgresql+asyncpg://harness:harness@host.docker.internal:5433/ai_harness_test_qa300);
- №17/19 фиксация автотестов; №23 real-smoke живого стенда :8000 (только чтение/негатив,
  stack_op в отчёте — до пересборки живой DELETE держит старый контракт).
