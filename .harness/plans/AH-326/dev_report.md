# Отчёт разработки AH-326 — принудительная остановка составляет запасной документ передачи

Дата: 2026-12-16. Ветвь: task/AH-326 (worktree AH-326). Прогоны: разработка
(два сеанса — второй продолжил с оборвавшегося на П.7).

## Что сделано

СТ FNR_17 §4.3.3.2 п.8: при принудительной остановке прогона (стоп-запрос
свипа тика — раннер без доставки команды, пауза/удаление проекта, истёкший
`daemon.stop_grace_seconds`) документ передачи составляет демон и сохраняет
в те же два места. Прежде составление жило только в ветке приёма отчёта
(`_accept_stopped_run`, handoff.py) — до неё отменённая сопрограмма
(CancelledError, BaseException) не доходит, и force-ветка `_force_stops`
(stops.py) закрывала прогон «прерван»/paused без документа и файла.

1. **Общий сохранитель** `HandoffMixin._save_handoff_document`
   (ai-harness/daemon/scheduler/handoff.py:260): файл
   `.harness/handoffs/<код>.md` (`_document_path`) с ветвлениями СТ
   §4.3.3.2 п.9 (OSError — каталог недоступен) и п.10 (у проекта нет пути)
   → запись есть, файла нет, пометка для хроники вызывающего; запись
   `task_artifact` kind=handoff версии max+1 через `_record_body`
   (лимит 20000 с пометкой обрезки, CHECK базы).
2. **Приём-путь** `_accept_stopped_run` переведён на сохранитель
   (handoff.py:410) без смены поведения.
3. **Force-ветка** `_force_stops` (ai-harness/daemon/scheduler/stops.py:184,
   ветка `finished is None`): перед `release_reservation` вызывается
   `_force_stop_handoff` (stops.py:200) — `_fallback_document(session,
   task, run, task_repo_root(project.path, task.repo_path), None)`: время
   работы прогона, открытые пункты чеклиста, состояние рабочей копии,
   последние действия из лога, в шапке «Составлен демоном»; создающий
   записи — `run.agent_id`; хроника «Документ передачи составлен демоном
   (принудительная остановка: <причина>) — запись handoff vN» + пометка о
   файле. Сбой составления не блокирует закрытие прогона: savepoint
   `begin_nested` (образец reservation.py:36–47; урок AH-303 — id/код/агент
   сняты строками до составления, ORM-объекты после отката не читаются),
   `except Exception` только логирует; коммит шага stops.py не менялся.
4. **Ручной перехват** (ФТ-ah-32) документа по-прежнему не оставляет — его
   стоп-запрос не ставится, force-ветка не выполняется.

## TDD

- RED (коммит 7032805): новый
  ai-harness/tests/daemon/test_force_stop_handoff.py — 4 теста падали ровно
  на отсутствии записи/файла (NoResultFound), репро по шаблону
  .harness/plans/AH-326/repro_test_template.py.
- GREEN (коммит 2eca58f): те же 4 зелёные; приём-путь не изменился.
  - AC-1 test_force_stop_composes_fallback_handoff: force-stop со
    стоп-запросом → запись handoff v1 «Составлен демоном» (время работы,
    открытый пункт, состояние копии, действия лога) + файл
    .harness/handoffs/<код>.md; прогон «прерван»/paused, stopped_at,
    резерв снят, вопрос закрыт.
  - AC-2 test_force_stop_second_stop_makes_v2_and_overwrites_file:
    повторная остановка → v2 (max+1), файл перезаписан.
  - п.9 test_force_stop_unavailable_dir_record_without_file: каталог
    недоступен → запись есть, файла нет, пометка в хронике.
  - п.10 test_force_stop_no_project_path_record_only: пути нет (пустая
    строка — project.path NOT NULL) → запись есть, файла нет, пометка.

## Проверка

- Целевой стоп-стек: test_force_stop_handoff (4) + test_handoff_document
  (8, AC-4.3.3.1–.8 — приём-путь не изменился) + test_tick_stops (12) =
  24 passed.
- Полный регресс `pytest tests/daemon tests/backend`: 725 passed, 6 failed
  — все 6 наследованные от main (список идентичен baseline до фикса,
  см. dev_notes.md П.1; к носителю бага отношения не имеет —
  порядокозависимое загрязнение БД в справочниках). Новых падений нет.
- harness_check: см. summary отчёта прогона.
- Документация: CHANGELOG «Незаголовочное» (образец AH-307/AH-306); СТ
  FNR_17 §4.3.3.2 п.8–12 и naming_conventions «Документ передачи» сверены —
  не меняются (уже предписывают фиксируемое поведение). stand.json —
  изменений нет (правки только в daemon/scheduler и тестах, миграций нет),
  снапшот в досье обновлён дословной копией live-манифеста.

## Коммиты

- 7032805 test(daemon): RED — force-stop со стоп-запросом не оставляет
  документа передачи
- 2eca58f fix(daemon): принудительная остановка составляет запасной
  документ передачи
- docs(changelog): CHANGELOG + досье (dev_notes, dev_report, снапшот)

## Открытое (за рамками постановки)

U-4507ab42 (low): распространить составление документа демоном на свип
потерянного пульса `_sweep_dead_runs` (ticks.py:726–748) — тот же класс
«остановка принудительная», вне объёма AH-326. Рекомендуется отдельной
задачей (та же связка `_fallback_document` + `_save_handoff_document`).
