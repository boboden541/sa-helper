# AH-287 — чекпойнт тестирования (qa-run, 11.12.2026, прогон 1 — в работе)

Среда: worktree task/AH-287 @ a1a1648 (HEAD не менялся с ревью). Автонаборы:

- **№1 PASS** — `pytest tests/daemon -q` → **147 passed** (21.6 с), 0 failed; в составе
  test_stop_hook.py 9 тестов.
- **№9 PASS (юнит)** — `pytest tests/daemon/test_stop_hook.py -v` → **9/9 passed**,
  включая test_nft_denial_latency_and_facts_budget (НФТ-1 замер + НФТ-2) и
  test_stop_instruction_empty_checklist_and_failed_facts.
- **№10 PASS (юнит-часть)** — замер НФТ-1 внутри test_nft_denial_latency_and_facts_budget зелёный;
  живая часть — проба п.4.
- **№11 PASS (юнит + дифф)** — test_runner_capability_flag и
  test_stop_hook_attached_always_and_first зелёные; `git diff 232a4c3..HEAD` —
  report_contract.py ОТСУТСТВУЕТ (0 вхождений). Живая контрольная часть — проба.
- **№2** — backend: первая попытка на общей ai_harness_test упала (23 failed/11 errors) —
  ГОНКА С ПАРАЛЛЕЛЬНЫМ QA-ПРОГОНОМ другой задачи (ah298_probe_* в списке БД; ObjectInUseError
  «2 other sessions»); повтор на общей БД: 2 failed/341 passed — та же гонка. Решение:
  TEST_DATABASE_URL на ВЫДЕЛЕННУЮ БД ai_harness_test_ah287 (конфтест выводит имя БД из URL,
  tests/conftest.py:19-23) → **343 passed** (18.6 с). ruff check . → «All checks passed!»;
  scripts/check_file_length.py → OK (≤800). Пункт закрыт на выделенной БД, гонка — не дефект
  задачи (среда), фиксируется наблюдением.

Контур пробы (маршрут 2 плана — прямой ClaudeCodeRunner.run(req) пробой-скриптом, колбэки —
РЕАЛЬНЫЕ фабрики демона из daemon/scheduler/run.py:475+):

- scratch-БД **ah287_qa** на постгресе стенда :5433 — уже поднятая прошлой сессией:
  миграции head 0025, seed_dev (проект «AI Harness» mnemonic AH, 15 агентов), живая БД
  ai_harness не тронута (только чтение при разводке маршрута модели).
- Модель: активное подключение стенда = z.ai (protocol anthropic, glm-5.3-flash) — маршрут
  доступен из контейнера агента (моя сессия работает через него же). litellm:4000 стенда
  пуст (models=[]), не годится.
- Задача-проба с открытыми пунктами чеклиста — создаётся в ah287_qa; отметка остановки —
  прямой UPDATE task_run.stop_requested_at в scratch (писателя AH-286 нет — согласованный стык).
- Сценарии: прогон 1 — политика off (№3/4/5/6/8/10-живая); прогон 2 — политика ask (№7 +
  контроль ask без отметки для №11); stop-записей до отметки быть не должно (№11-живая).

Далее: seed пробы → прогон 1 (off) → прогон 2 (ask) → отчёт.

---

# Чекпойнт 2 (11.12.2026, прогон 2 — сессия сменилась, /tmp/ah287_probe утрачен)

**Сохранность свидетельств**: /tmp прежней сессии удалён, НО scratch-БД ah287_qa на
постгресе стенда :5433 жива — в ней полные логи прогонов 1/1b прошлой сессии:

- Прогон 1 (run_id 98676908-552f-46fd-b198-dc8fc2797e5b, задача AH-9001, off):
  отметка 08:30:54 → СЛЕДУЮЩИЙ вызов (Grep, seq 23 08:31:16) отклонён, seq 24
  kind='stop' с ПОЛНОЙ инструкцией и ВСЕМИ 4 фактами: «Время работы прогона: 43 с»,
  2 открытых пункта [tester] №№1–2 с текстом и (todo), «ветка task/AH-287-probe,
  рабочая копия чиста», «Последние действия агента» (12 строк из лога). Это живые
  AC-4.3.2.6 + AC-4.3.2.2 (случай открытых пунктов).
- Прогон 1b (a43e2c63-ed6f-400a-a472-7c06592cc23e): отметка 08:32:55.081 → ПЕРВЫЙ же
  следующий вызов (Read, seq 9 08:32:56.219) отклонён, seq 10 stop 08:32:56.258 —
  живой AC-4.3.2.1 + латентность отказа 39 мс (НФТ-1 живьём).

**Автонаборы перепрогнаны в текущей сессии** (свежие числа): tests/daemon 147 passed
(12.0 c); tests/backend на выделенной ai_harness_test_ah287 343 passed (15.7 c);
ruff «All checks passed!»; check_file_length OK. Пункты №1, №2, №9, №10(юнит), №11(юнит+дифф)
подтверждены заново.

**Контур пробы пересобран** (прошлый скрипт утрачен): worktree /tmp/ah287p2/wt на ветке
task/AH-287-probe @ 237f43d; скрипт /tmp/ah287p2/probe_run.py — прямой
ClaudeCodeRunner.run(req), колбэки РЕАЛЬНЫЕ фабрики Daemon (_stop_requested_factory,
_stop_facts_factory, _command_ask_factory, _command_policy_for, _ask_person_factory),
on_event пишет task_run_log как демон. БД из скрипта: postgresql+asyncpg://…@ai-harness-postgres:5432/ah287_qa
(host.docker.internal из сессии агента не резолвится, docker-DNS имя работает);
AI_HARNESS_TOKEN_KEY взят из окружения ai-harness-daemon — расшифровка токена
подключения z.ai в ah287_qa проверена (tail ****bLxk совпал).

**Оставшиеся живые проверки**: прогон A (off, AH-9001 с ЗАКРЫТЫМ чеклистом — живое
«открытых пунктов нет», №6) — отметка после 1-го tool_result, далее 4 отказа
подряд (2 Bash, Read, mcp__harness__verify_claims — №5/№8, латентность №10);
прогон B (enforce, AH-9002) — рискованный Bash (docker volume ls) под отметкой:
отказ с инструкцией, НОЛЬ вопросов command_ask/task_question (№7); прогон C
(enforce, AH-9003, без отметки, автоответ «Разрешить») — контроль №11: инструменты
работают, вопрос согласия создаётся и разрешается, stop-записей нет. Затем
backend из worktree против ah287_qa на :2800 — GET /api/v1/runs/{run_id}/log (№4).

---

# Чекпойнт 3 (11.12.2026, прогон 3 — сессия 3; причина сбоя runA найдена и устранена)

**Корень сбоя прогона A прошлой сессии** (NoResultFound AH-9001 / «Python видит другие
задачи»): в окружении сессии агента уже стоит `DATABASE_URL=postgresql+asyncpg://…@postgres:5432/ai_harness`
(ЖИВАЯ БД), а probe_run.py использует `os.environ.setdefault` — дефолт не применился,
скрипт смотрел в живую БД, где AH-9001 нет. Артефакт среды, НЕ дефект кода задачи.
Фикс: явный `DATABASE_URL=…@ai-harness-postgres:5432/ah287_qa` в команде запуска.
Вторая причина сбоя: прогон 1b остался «активным» (finished_at NULL) → UniqueViolation
uq_task_run_active; закрыт принудительно (outcome=failed, scratch-БД).

**Автонаборы этой сессии (свежие числа)**: tests/daemon **147 passed** (13.2 c);
tests/backend **343 passed** (21.4 c) — обе на выделенной ai_harness_test_ah287
(postgres:5432, не host.docker.internal — из сессии не резолвится); ruff «All checks
passed!»; check_file_length OK; `pytest tests/daemon/test_stop_hook.py -v` **9/9**
(включая test_runner_capability_flag, test_stop_hook_attached_always_and_first,
test_nft_denial_latency_and_facts_budget, test_stop_instruction_empty_checklist_and_failed_facts);
`git diff 232a4c3..HEAD --stat -- '*report_contract*'` — 0 вхождений. Пункты №1, №2,
№9, №10(юнит), №11(юнит+дифф) закрыты свежими прогонами.

**Прогон A запущен** (11:32:10, run_id b5d936f7-f299-451c-bc99-20f1f277c050, attempt 3):
task AH-9001, policy off, flip-after 1, max-turns 30. Ожидаю: отметка после 1-го
tool_result → шаги 2–5 (Bash/Read/mcp verify_claims/Bash) отклонены подряд — №4(ж), №5,
№6(«открытых пунктов нет»), №8, латентность №10.

---

# Чекпойнт 4 (11.12.2026, прогон 4 — свидетельства прогона A собраны из БД)

**Прогон A**: процесс погиб со сессией 3 (лог оборван на seq 30, REPORT нет) — прогон
закрыт принудительно (outcome=failed, scratch). ВСЕ свидетельства в ah287_qa целы:

- 4 отказа подряд после отметки: seq 9→10 (Bash), 14→15 (Read), 19→20 (**ToolSearch** —
  конвейерный загрузчик схемы mcp__harness__verify_claims — тоже отклонён), 28→29 (Bash
  повторно). РОВНО одна stop-запись на отклонённый вызов — двойного emit НЕТ (advisory-3
  не воспроизвёлся). Политика off весь прогон → AC-4.3.2.1 живьём + №8.
- Латентности отказа: 0.026 / 0.028 / 0.020 / 0.032 с — НФТ-1 (≤1 с) живьём (№10-живая).
- Текст инструкции: директивная часть (3 строки + «Факты прогона:») совпадает дословно во
  всех 4; различаются только ЗНАЧЕНИЯ фактов (время 32с→34с→36с→1мин; recent_actions
  растёт) — stop_hook пересобирает факты на КАЖДЫЙ отказ (кэш stop_state["instruction"]
  читает только guard-путь bash_hook, harness_tools.py:358; stop_hook всегда rebuild,
  :337-339). Наблюдение к advisory-3 (не дефект).
- payload всех 4 событий: data={"facts": {...}} — guard-путь с data={} (advisory-2) НЕ
  сработал ни разу. facts: run_elapsed / open_checklist=[] / worktree «ветка
  task/AH-287-probe, рабочая копия чиста» / recent_actions.
- «открытых пунктов нет» — дословно в тексте при пустом чеклисте (№6, случай Б).
- Прогон 1 (98676908) — случай А №6: в stop-тексте 2 открытых пункта [tester] №1/№2 с
  текстом и статусом (todo), время 43 с, ветка+чистота, последние действия. AC-4.3.2.2
  оба случая живьём.

**Свежие автонаборы ЭТОЙ сессии**: tests/daemon **147 passed** (12.4 с);
tests/backend **343 passed** (19.0 с) — TEST_DATABASE_URL=…@ai-harness-postgres:5432/
ai_harness_test_ah287 (конфтест сам создаёт/пересоздаёт БД из URL, tests/conftest.py:22-30);
ruff «All checks passed!»; check_file_length OK; test_stop_hook.py **9/9**; git diff
232a4c3..HEAD -- '*report_contract*' — 0 вхождений.

**Режимы политики**: в коде только enforce/off (command_policy.py:34-35); «ask» из
плана = enforce (вопрос согласия рискованной команды). `docker volume ls` матчится
ask-паттерном `^docker\s+(rm|rmi|volume|…)` (command_policy.py:70) → в enforce спросит,
в off — allow. Прогоны B/C — enforce (UPDATE app_setting daemon.command_policy).

Далее: прогон B (enforce, AH-9002, №7) → прогон C (enforce, без отметки, автоответ, №11-живой)
→ backend GET /api/v1/runs/{run_id}/log (№4-ж) → отчёт.

---

# Чекпойнт 5 (11.12.2026, прогон 5 — живой контур завершён, отчёт записан)

**Прогон B** (11:46:58, enforce, AH-9002, flip-after 1, outcome=success):
отметка после шага 1 → рискованный `docker volume ls` отклонён с инструкцией
остановки (латентность 0.035 с ×2 emit); **task_question=0, command_ask=0** —
AC-4.3.2.5 ✓. НО: на этом вызове ДВЕ stop-записи (seq 10/11, разнесены на 178 мкс):
stop_hook с data={"facts"} и guard с data={} — тексты байт-в-байт равны, агенту один
tool_result. Причина: конкурентное исполнение обоих хуков (guard прочитал кэш ДО
записи stop_hook) — ЖИВОЕ воспроизведение advisory-3 + advisory-2 (не дефекты по
формулировке чеклиста №8). Заодно это закрывает неизвестность U-6a3bbb75: совпадающие
PreToolUse-хуки исполняются ВСЕ и КОНКУРЕНТНО.

**Прогон C** (11:54, enforce, AH-9003, БЕЗ отметки, автоответ «Разрешить»,
outcome=success): stop_records=0, task_questions=1, command_ask=1 (docker volume ls
спросил человека, разрешён, выполнен), Read выполнен — контроль AC-4.3.2.4 ✓ (№11-живой).

**API-контроль (№4-ж)**: backend из worktree против ah287_qa на :2800 →
`GET /api/v1/runs/{run_id}/log` = 200 OK: run A — 30 items / 4 stop, run 1 — 28 items /
1 stop; в выдаче все части инструкции и 4 факта. Живая БД ai_harness не тронута
(после 11:00 в ней только демоновские прогоны AH-287/AH-282).

**Итог сессии**: все 11 пунктов чеклиста закрыты; отчёт — qa_report.md в досье;
переход in_testing → done. Оба advisory ревью воспроизведены и зафиксированы как
наблюдения.
