# AH-306 — прогресс тестирования (рабочая заметка, кандидат в qa_report)

Дата: 13.12.2026 · Тестировщик · ветка task/AH-306 (924e475 fix, 3ff8265 CHANGELOG)

## Выполнено

### П.8 Юнит-подтверждение AC-1 — ПРОЙДЕН
- `TEST_DATABASE_URL=postgresql+asyncpg://harness:harness@host.docker.internal:5433/ai_harness_test
  python3 -m pytest tests/daemon/test_project_paths_tick.py` в worktree ai-harness:
  **16 passed in 14.23s**.
- Ключевые тесты видимы и зелёные:
  - `test_unknown_transition_open_until_ok_resolves` (unknown→ok снимает — AH-306);
  - `test_ok_to_ok_leaves_open_notification_alone` (guard ok→ok);
  - регресс raising: `test_ac_421_2_missing_raises_notification_once`,
    `test_ac_421_3_recovery_resolves_notification`, `test_ac_421_4_readonly_raises_notification`.

### П.9 Real-smoke живого стека — ПРОЙДЕН (не-мутационные GET :8000)
- `GET /api/v1/healthz` → `{"status":"ok"}`.
- Согласованность «pathStatus=ok ⇒ нет открытых provider_or_path_down этой мнемоники»:
  НАРУШЕНИЙ НЕТ (открытых path-уведомлений вообще 0).
- Baseline живого стека на 13.12.2026 для post-merge re-теста AH-кейса:
  - проекты: AH=ok, MNP=unknown (архив), STP1=ok (архив), STP2=ok (архив),
    SW55=ok, TEST=missing («Каталог не существует: /Users/rustam/Desktop/test_project»),
    VITRINA=ok;
  - открытые уведомления только процессные (waiting_testing ×3, merge_conflict,
    agent_question) — provider_or_path_down НЕТ.

## Интеграционные пробы в песке (13.12.2026, продолжение сессии 2)

### П.1 Стенд — ПОДНЯТ И ЗДОРОВ
- Образы ai-harness-{backend,daemon}:ah-306 собраны (backend дозборовался в
  сессии 2). Подъём: standalone compose v5.8.1 (плагина docker compose нет),
  **binды требуют override на хостовые пути**: AH_SANDBOX_OVERRIDE=
  /tmp/ah306/sandbox-override.yml — Docker Desktop шарит /Users/rustam, а не
  контейнерный /app/host-home («mounts denied ... not shared from the host»).
  Override заменяет source у тех же target (merge по target), HARNESS_HOST_HOME=/Users/rustam.
- GET :21200/api/v1/healthz = {"status":"ok"}; GET /projects = [] (миграции
  стартом backend применились, база ai_harness_sandbox свежая); пульс демона
  18 c (тик 10 c). Все 4 контейнера healthy; litellm рестартует — в песке нет
  ключей провайдера, fake-runner ему не нужен. Стек+2 образа в реестре ресурсов.
- Фикс в образе демона подтверждён: docker exec harness-ah306-daemon grep
  → ticks.py:412 `("missing", "readonly", "unknown")`.

### П.2 Два битых проекта — ПРОЙДЕН
- НЮАНС: POST /projects требует `name` (DTO ProjectInput.name: str, ck_project_name_len
  1..64) — в чеклисте тела без name давали 500 (CheckViolation), повтор с name.
- TQ6 id=953c6972-…, TQ7 id=c58c6ee4-…; пути /tmp/ah306-{broken,ctrl};
  prepare_path создал каталоги в backend-контейнере, демон их не видит.
- ≤2 тика: оба pathStatus=missing, pathDetail «Каталог не существует: …»;
  GET /notifications — ровно 2 открытых provider_or_path_down (TQ6, TQ7,
  «Путь проекта … недоступен…»); SQL: 2 строки resolved_at IS NULL.
  NOTE: GET /notifications отдаёт {"items": [...]}, не голый массив.
- Фронт песка :21288 отвечает HTTP 200 (браузера в среде нет — наблюдение API).

### П.3 Контрольная проба missing→ok — ПРОЙДЕН (прецедент AH-294)
- docker exec harness-ah306-daemon mkdir -p /tmp/ah306-ctrl → ~3 тика:
  уведомление TQ7 исчезло из GET, SQL resolved_at=10:15:25 NOT NULL
  (снято ДЕМОНОМ), pathStatus TQ7=ok; TQ6 остался открытым.

### П.4 ГЛАВНЫЙ СЛУЧАЙ unknown→ok — ПРОЙДЕН (AC-3, ре-тест AH-294 №12)
- PATCH /projects/953c6972-… {"path":"/tmp/ah306-fixed"} → {"ok":true};
  немедленный GET: pathStatus=unknown, pathDetail=None, checkedAt=None
  (штатный сброс СТ п.10). mkdir /tmp/ah306-fixed в ДЕМОНе до тика.
- ~3 тика (≤2 тика проверки): уведомление TQ6 снято ДЕМОНОМ — open: 0,
  SQL resolved_at=10:15:55 NOT NULL; pathStatus=ok, pathDetail=''.
  Изоляция: строка TQ7 не тронута, чужих уведомлений нет.
- Удержание ≥3 тиков: open по-прежнему 0, resolved_at не изменились,
  оба проекта ok — уведомление не возвращается.

### П.5 Негатив guard ok→ok — ПРОЙДЕН
- SQL-INSERT пробы (id b3c06e0f…, code=TQ6, event_key=provider_or_path_down,
  «Проба AH-306: зависшее») → видна в GET. 3 тика при pathStatus TQ6=ok
  (переходов нет): проба ОСТАЛАСЬ открытой — демон резолвит только на
  переходе. Ручное снятие POST /notifications/b3c06e0f…/resolve → HTTP 200,
  {"ok":true}, проба исчезла, resolved_at NOT NULL.

### П.6 Регресс raising ok→missing — ПРОЙДЕН
- docker exec демона rm -rf /tmp/ah306-ctrl → ~3 тика: НОВОЕ открытое
  уведомление TQ7 («Каталог не существует…»), pathStatus TQ7=missing.
- Идемпотентность raising в SQL: по TQ7 ровно ДВЕ строки — одна resolved
  (п.3, 10:15:25) + одна открытая (10:17:55); дублей открытых нет.

### П.7 Провайдерная изоляция — ПРОЙДЕН
- SQL-INSERT пробы code='SYSTEM', event_key=provider_or_path_down
  (id 7a4a71b1…, «Проба AH-306: SYSTEM») → mkdir /tmp/ah306-ctrl в демоне
  (TQ7 missing→ok) → ~4-й тик: TQ7 снят демоном, SYSTEM-проба ОСТАЛАСЬ
  открытой (резолв по мнемонике не задевает code='SYSTEM'). Снята вручную
  POST /notifications/7a4a71b1…/resolve → 200.
- Финальная история песка: 5 строк, все resolved (2 демоном по переходам
  missing→ok/unknown→ok, 1 демоном raising-переход, 2 вручную).

### П.10 Уборка — ПРОЙДЕНА
- compose down -v --remove-orphans: контейнеров/volume/сетей harness-ah306-*
  нет (проверено docker ps -a / volume ls / network ls).
- Ресурс stack harness-ah306 в реестре закрыт (note «СНЁСЕН», updated).
- Живая база не затронута: GET :8000/projects до и после — одинаковый список
  7 проектов (AH, MNP, STP1, STP2, SW55, TEST, VITRINA), TQ6/TQ7 только в
  песочной ai_harness_sandbox и снесены вместе с томом; healthz живого = ok.
- Образы :ah-306 остались в реестре как доказательства прогона (запись
  images сохранена).

## Инфраструктура песка (в процессе)
- `.env.sandbox` создан в worktree ai-harness: проект harness-ah306, порты
  21200/21288/21353 (свободны), DAEMON_FAKE_RUNNER=1, DAEMON_TICK_SECONDS=10,
  образы ai-harness-{backend,daemon}:ah-306.
- НЮАНС СРЕДЫ: плагина `docker compose` в контейнере нет — используется
  standalone-бинарник v5.8.1
  `/app/.../sa-helper/ai-harness/.harness/tools/docker-compose-linux-aarch64`
  (синтаксис `--env-file/-p/--profile` тот же; scripts/sandbox.sh без правки
  не работает — у него захардкожен `docker compose`).
- Образ ai-harness-daemon:ah-306 собран; фикс в образе подтверждён:
  `docker run --rm ai-harness-daemon:ah-306 grep -n ...` → ticks.py:412
  содержит `("missing", "readonly", "unknown")`.
- Образ backend: первая сборка упала (pip ReadTimeout от files.pythonhosted.org —
  сетевой сбой), повтор идёт. Зарегистрировано: image ai-harness-daemon:ah-306
  (реестр id 0c520438).

## Замечание по чеклисту (для себя)
- PUT /tasks/AH-306/checklists/tester перенумеровывает позиции в 0-базные
  (checklists.py put_checklist, position=0 от начала). Чтобы пункты в БД
  совпадали с нумерацией постановки 1..10, первой строкой добавлен заголовок
  «##### Чеклист тестировщика (AH-306)» (kind=heading, position 0).
  Испорченное состояние (статусы съехали на 1 позицию) исправлено: Юнит=done,
  Real-smoke=done, Уборка=todo — проверено GET.

## Синхронизация ветки (обязанность QA по методологии)
- Ветка task/AH-306 отставала от main (слит AH-295: фикс scripts/sandbox.sh
  fd55749 «приоритет COMPOSE_PROJECT_NAME из env песка», command_policy,
  пауз-гонки, ProjectRow и пр.).
- Пересечение диффов — только ai-harness/CHANGELOG.md; `git merge main`
  прошёл БЕЗ конфликтов (merge-коммит e8cbba9), фикс цел:
  ticks.py:412 содержит ("missing", "readonly", "unknown").
- Юнит-регресс на объединённом дереве: tests/daemon — **263 passed** (первый
  прогон 262 passed + 1 error в фикстуре test_ac_421_6 — транзиентный
  (subprocess-warning под нагрузкой): тест зелёный отдельно и в файловом
  прогоне; повтор полного набора чистый).
- Симлинк .claude → .claude главного чекаута восстанавливлен после слияния
  (он блокировал stash при merge; удалял на время операции, не коммитил).
