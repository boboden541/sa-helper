# AH-291 — план · СТ FNR_17 §4.5.3 «Вид handoff в API отчётов задачи»

Дата: 2026-12-11 · Планировщик · Досье: `.harness/plans/AH-291/dossier.md`.

## 1. Цель одной строкой

`GET /api/v1/tasks/{code}/artifacts/{kind}` читает 4-й вид `handoff` (все версии по
возрастанию, состав ответа прежний); `POST` того же пути handoff отклоняет с 400
(«Вид handoff записывает только демон»), прежние три вида работают как раньше.

## 2. Объём

- **Атомарная задача** — подзадач нет, DAG не строится. Один файл кода:
  `ai-harness/backend/src/api/controllers/journal/artifacts.py` (GET-allowlist :31,
  POST-allowlist :73-74). Один новый тестовый файл:
  `ai-harness/tests/backend/test_artifacts_kinds.py`.
- Миграций нет (CHECK на 4 вида и лимит 20000 уже в 0025, AH-280). Фронт, демон,
  usecase, контекст-бандл — не трогаются.

## 3. Шаги (TDD)

1. **Red:** тесты AC-4.5.3.1…5 в `tests/backend/test_artifacts_kinds.py` —
   прямой вызов контроллеров с фикстурами `session`/`actor_id` (образец —
   `test_journal_stage5.py`), ошибки через `pytest.raises(ApiError)`.
2. **Green:** расширить GET-allowlist до 4 значений; в POST ветвить — handoff →
   400 «Вид handoff записывает только демон», вне 4 значений → 400 «Неизвестный
   вид артефакта» (решения — dossier §5).
3. **Регресс:** полный `pytest tests` (tests/backend и tests/daemon) зелёный;
   Eve-тесты §4.5.3 старого канона не задеваются.
4. **stand.json:** примечание о видах артефактов в `backend.description`
   (`ai-harness/.harness/stand.json`, git-ignored, основной чекаут).
5. **CHANGELOG.md + коммит** `feat(api): ... (AH-291, СТ FNR_17 §4.5.3)`.

## 4. Тестовый стенд

Манифест `ai-harness/.harness/stand.json` существует (backend :8000, frontend :8088,
postgres :5433 — self-hosted исключение). Тестовая БД:
`postgresql+asyncpg://harness:harness@host.docker.internal:5433/ai_harness_test`
(`unit.backend` манифеста). Задача портов/схем/сервисов не меняет — правка описательная.

## 5. Риски и границы

- Порядок «вид → задача» (400 раньше 404) сохраняется — dossier §5.2, §7.
- Не путать с базовым СТ §4.5.3 (Eve) — dossier, шапка.
- Границы: запись handoff — демон (§4.3.3, готово), UI блока — §5.3.1 (другая задача).

## 6. Карта AC

| AC | Тест (имя) | Пункт чеклиста |
|---|---|---|
| AC-4.5.3.1 | `test_handoff_versions_ascending` | 1, 2 |
| AC-4.5.3.2 | `test_handoff_empty_versions` | 1, 2 |
| AC-4.5.3.3 | `test_unknown_kind_rejected` | 1, 2, 4 |
| AC-4.5.3.4 | `test_task_not_found_404` | 1, 4 |
| AC-4.5.3.5 | `test_manual_handoff_rejected_previous_kinds_intact` | 1, 3, 4 |
