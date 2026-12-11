# AH-288 — отчёт этапа «В работе» (СТ FNR_17 §4.3.3, документ передачи)

Дата: 10.12.2026 · Ветка: task/AH-288 · Набор: 492 passed (481 baseline + 11 новых)

## Что сделано

Все 9 пунктов developer-чеклиста закрыты. Два прогона: первый (оборван мягким
лимитом ходов после GREEN и daemon-набора) — реализация и тесты; второй —
проверка диффа, полный набор, линт-гейты, CHANGELOG, коммиты.

1. **Контракт отчёта** (`daemon/runner/report_contract.py`): поле
   `RunReport.handoff_md: str|None`; строгий `_report_from` принимает непустую
   строку как есть (без strip — файл точная копия отчёта); мягкий парсер поле
   НЕ извлекает (прецедент claims/tasks_create). `REPORT_CONTRACT` дополнен
   правилом: заполнять `handoff_md` только при остановке прогона по запросу
   остановки. Тесты — `test_report_parsing.py` (разбирается, битое
   игнорируется, мягкий парсер не извлекает, контракт описывает правило).
2. **Точка приёма** (`daemon/scheduler/run.py:367-373`): после оракулов
   (`_after_run`) и лога «прогон завершён», ДО блока комментариев,
   circuit-breaker и `_apply_report` — `self._accept_stopped_run(...)`; True →
   возврат из обычного применения (circuit не вызывается — остановка по
   запросу не сбой провайдера). Ранний возврат до блока комментариев гарантирует,
   что `[handoff]`-комментарий HANDOFF_OUTCOMES не дублирует документ.
3. **Новый модуль** `daemon/scheduler/handoff.py` (HandoffMixin в Daemon,
   scheduler.py): fresh-чтение `task_run.stop_requested_at` по run_id; гвард
   stale (задача сошла со статуса прогона → False, работает прежняя ветка
   `[незавершённый отчёт]`); сбой приёма → False, отчёт идёт обычным путём
   (приём не роняет прогон).
4. **Сохранение документа**: файл `.harness/handoffs/<код>.md` в корне целевого
   репозитория — `host_to_container(task_repo_root(project.path,
   task.repo_path))`, полный текст, перезапись при повторной остановке;
   запись `TaskArtifact(kind='handoff')`, версия max+1; при >20000 знаков body
   записи обрезается так, что пометка «…обрезано до 20000 знаков при
   сохранении записи» уместится в CHECK `ck_task_artifact_handoff_len`
   (файл — всегда полный текст). Каталог недоступен / у проекта нет path →
   файла нет, запись есть, пометка в хронике, закрытие прогона не падает.
5. **Запасной документ демона** (handoff_md пуст/нет отчёта, в т.ч. no_report):
   пометка «Составлен демоном», разделы — время работы (started_at→stopped_at),
   открытые пункты чеклиста (NOT IN done/closed, все виды), состояние рабочей
   копии (git status --porcelain: категории + до 10 путей; сбой git не роняет),
   последние действия (`handoff_lines(limit=8)`); reason_code=`paused`.
6. **Закрытие остановленного прогона**: `close_open_questions(run_id)`;
   комментарии агента сохраняются (до 5, как в обычном пути);
   `release_reservation(interrupted, handoff|paused, commit=False)` +
   `UPDATE task_run SET stopped_at` (гард `stop_requested_at IS NOT NULL` —
   CHECK `ck_task_run_stop_state`); статус задачи и retry_count НЕ меняются;
   хроника-эпизод о приёме/составлении документа. Всё — одна транзакция.
7. **Применение отчёта остановленного прогона**: только
   `_apply_checklist_updates`; переход, связи и tasks_create НЕ применяются
   (СТ молчит — решение dossier.md §5.4, следующий прогон переотчитается).
8. **Отчёт БЕЗ стоп-запроса** (`stop_requested_at IS NULL`) с handoff_md —
   поле игнорируется, отчёт по обычным правилам (AC-7). Ручной перехват
   `interrupt` (ФТ-ah-32) не ставит `stop_requested_at`; CancelledError —
   BaseException, проходит мимо `except Exception` демона — документа нет
   (AC-8), прежнее поведение сохранено.

## Тесты

`tests/daemon/test_handoff_document.py` — 8 тестов по паттерну
`test_handoff_comment.py` (_test_db, FakeRunner(script=...), daemon._run_task):
AC-4.3.3.1 (файл+запись v1+закрытие+статус/попытки+вопросы закрыты),
AC-4.3.3.2 (v2+перезапись файла), AC-4.3.3.3 (25000→20000 с пометкой в лимите,
файл полный), AC-4.3.3.4 (запасной демона, paused), AC-4.3.3.5 (недоступный
каталог: запись без файла, пометка в хронике), AC-4.3.3.6 (чеклист применён,
переход/связи/подзадачи нет), AC-4.3.3.7 (без стоп-запроса — обычные правила),
AC-4.3.3.8 (перехват — stop_requested_at не ставится, CancelledError мимо).
Плюс 3 теста парсера в `test_report_parsing.py`. RED→GREEN зафиксированы в
dev_notes.md (первый прогон).

## Проверки

- `pytest tests` → **492 passed** (TEST_DATABASE_URL postgres:5432,
  ai_harness_ah288_dev).
- `ruff check ai-harness`, `ruff format --check ai-harness` — чисто;
  `scripts/check_file_length.py` (≤800, baseline 0), `check_status_literals.py`
  (baseline 1) — OK.
- Попутная находка: 3 файла, влитые AH-280 (models/core.py, миграция 0025,
  test_project_conveyor_state.py), не проходили `ruff format --check` —
  доформатированы отдельным style-коммитом (ruff 0.17.3 из constraints и 0.17.7
  дают одинаковый вердикт — не расхождение версий).

## Границы (не трогал)

- Запрос на остановку и принудительная остановка — §4.3.1 (AH-286); контракт
  стыка — dossier.md §4 (обязательство доводить прогон до точки приёма).
- Попадание `.harness/handoffs/` в коммиты целевого репо — риск R-07, правила
  игнора вне FNR-17.
- API-allowlist артефактов (3 вида) не расширял: handoff демон пишет через ORM
  (dossier.md §2), API не тронуто.
