# AH-282 — ход тестирования (контрольные точки, qa_run, 11.12.2026, сессия 1)

Вход: чеклист тестировщика 16 пунктов (qa_prep.md), dev_report v3, review_report v4.
Сессия предыдущего агента оборвалась на пересоздании контейнера демона; продолжение отсюда.

## Предусловия и среда

- БД стенда `ai_harness` на миграции **0026** (≥0025 ✓; 0026 — из main, мои миграции не нужны).
  Колонки `project.path_status/path_checked_at/path_detail` на месте (проверено `\d project`).
- Параллельная сессия в 10:03/10:20 пересобрала backend+daemon из **main**-чекаута
  (compose-проект `ai-harness`, working_dir = main). Образ ветки `qa-ah282`
  (bc0b3f46741b, 01:44) сохранился.
- `docker compose` в среде агента ОТСУТСТВУЕТ (plugin не установлен) — пересборка
  классическим `docker build -f Dockerfile.daemon -t ai-harness-daemon:latest .` из worktree,
  пересоздание контейнера скриптом /tmp/ah282-recreate/recreate_daemon.py (репликация
  inspect-конфига; старый контейнер переименовывается в `ai-harness-daemon-pre-ah282`).
- Составлено в main и ветке одинаково (`git diff main HEAD -- docker-compose.yml` пуст);
  `pipeline-pause`/`pipeline-paused` есть в main (backend стенда имеет их).

## Выполнено (детали для чеклиста)

- **п.2 DONE**: каталог `/app/host-home/pp-qa-demo` создан; проект PQA
  `POST /api/v1/projects {"name":"PQA demo","mnemonic":"PQA","path":"/Users/rustam/pp-qa-demo"}`
  → id `ea285059-dd8f-4e56-9354-6801ff9f18b8`. Нюанс: поле `name` ОБЯЗАТЕЛЬНО
  (без него 500 `ck_project_ck_project_name_len` — план qa_prep указывал только mnemonic/path).
  Сразу после создания: `path_status='unknown'`, `path_checked_at=NULL`, `path_detail=NULL`
  (СТ §4.2.1.4 «Не проверен») — старый демон (main-код) path-колонки не пишет.
  auth_required=false → POST без cookie.
- **п.6 (автотест) DONE**: `pytest tests/daemon/test_project_paths_tick.py -q` → **15 passed** (14.65s),
  включая `test_ac_421_4_readonly_raises_notification`.
- **п.8 DONE**: `test_ac_421_5_timeout_unknown_and_tick_finishes` — в том же прогоне 15 passed.
- **п.9 DONE**: `test_unknown_transition_keeps_notification_open` — в том же прогоне.
- **п.12 (автотест) DONE**: `test_ac_421_8_project_deleted_between_read_and_write` — в прогоне.
- **п.13 DONE**: `test_nft_query_budget_two_statements`, `test_nft_one_disk_check_per_project` — в прогоне.
- **п.15 DONE**: `pytest tests/daemon -q` → **153 passed** (27.47s), 0 failed;
  `pytest tests/backend/test_project_conveyor_state.py tests/backend/test_pipeline_health.py
  tests/backend/test_journal_stage5.py -q` → **19 passed**. (TEST_DATABASE_URL=...5433/ai_harness_test).

## Ключевой код (ссылки для claims)

- `ai-harness/daemon/path_check.py:17` — CHECK_TIMEOUT_SECONDS=5.0; `:20` UNKNOWN_TIMEOUT_DETAIL;
  `:23-43` формула (isdir → missing; os.access W_OK → readonly; OSError → unknown).
- `ai-harness/daemon/scheduler/ticks.py:79-100` — _path_check_pool (выделенный executor, ревью B1);
  `:126-135` чтение не-архивных; `:151-156` таймаут/cancel; `:158-191` запись executemany
  одним запросом; `:167-174` подъем уведомления (ok|unknown→missing|readonly);
  `:175-176` снятие (missing|readonly→ok); `:167-176` переход в unknown уведомление не трогает.

## В работе сейчас

- Сборка образа из worktree (classic builder, шаг pip install) — фон.
- Далее: пересоздание контейнера демона → п.1 (проверка кода ветки в контейнере) →
  п.3 (ok) → п.4 (missing+уведомление+идемпотентность) → п.5 (восстановление) →
  п.11 (пауза) → п.10 (архив+удаление) → п.14 (путь вне home) → п.6/7 (ro-маунт
  эмпирически: os.access W_OK от root на ro-mount — если True, root-нюанс подтверждается
  и для ro-маунта, стендовая часть фиксируется как невоспроизводимая) → п.16 (очистка/откат).
