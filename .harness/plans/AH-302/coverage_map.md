# AH-302 — перечень покрытия AC задач релиза 2 (AC-4.8.1.3, финал)

Дата: 15.12.2026 · Объём Р2: разделы СТ 4.7.1–4.7.3, 5.4.1 (AH-298…AH-301) + граница
изменения (AC-4.7.1.4, AC-4.3.1.6 — стенд). Формат: AC → автотест (файл · тест) или
отметка «проверка на стенде». Пути относительно `ai-harness/`. Все наборы зелёные
(прогон 15.12.2026, ветка task/AH-302: pytest backend 428 passed / 80.4 с, pytest
daemon 287 passed / 62.1 с, vitest 23 файла · 191 тест / 8.3 с, e2e 59 — 58 passed +
1 известный headless-флейк drag-мимики вне Р2, проходит на ретрае; носитель Р2
full-sweep 21/21 — evidence_audit.md §3, evidence_e2e.md).

**Релиз 1 (Р1)** — разделы СТ 4.1–4.6, 5.1–5.3 (AH-280…AH-296): 122 AC из 130
автотестами, 8 «проверка на стенде» — перечень итогом: `.harness/plans/AH-297/coverage_map.md`
(в git не входит; прецедент формата). Вместе Р1+Р2 — полное покрытие разделов 4 и 5 СТ FNR_17.

## 4.7.1 Миграция каскада внешних ключей (AH-298)

| AC | Покрытие |
|---|---|
| AC-4.7.1.1 (удаление проекта одной инструкцией, все связанные строки отсутствуют — состав §8.2) | tests/backend/test_project_cascade_delete.py · test_ac_4_7_1_1_project_delete_cascades_all_related_rows (:145) — ON DELETE каскад по всем связанным таблицам |
| AC-4.7.1.2 (ссылка пункта ПСИ на удаляемый баг очищается, пункт остаётся) | tests/backend/test_project_cascade_delete.py · test_ac_4_7_1_2_delete_bug_task_clears_psi_item_links (:318) |
| AC-4.7.1.3 (поведение ключей = объявлению в модели, по системному каталогу) | tests/backend/test_project_cascade_delete.py · test_ac_4_7_1_3_catalog_matches_model_ondelete (:361) — сверка каталога ограничений с CASCADE_FKS/SET_NULL_FKS |
| AC-4.7.1.4 (чужие задачи блокируют до отвязки; после — удаляются только свои) | автотест: tests/backend/test_project_cascade_delete.py · test_ac_4_7_1_4_foreign_story_tasks_block_until_unlinked (:407); **плюс проверка на стенде** (граница изменения): песочный стек AH-302 15.12.2026 — проект DEL4X с межпроектными под-историями DEL5X-1/2 и связью DEL5X-3→DEL4X-2 удалён API-сценарием (confirm+ack): чужие задачи живы (200), story/связь сняты, хроника отвязки rule_code=project_deleted, экспорт DEL4X_20261215_075306.json — evidence_stend.md §1 |
| AC-4.7.1.5 (понижение возвращает поведение, повторное поднятие без ошибки) | tests/backend/test_migrations.py · test_upgrade_downgrade_reupgrade (:154) — head 0030 → 0025 → 0024 → base → head |
| AC-4.7.1.6 (НФТ 4.7.1.5: длительность миграции, блокировка записи) | **стенд/замер при прогоне**: up→down→up на тестовой БД — 2.62 с (прогон 15.12.2026, --durations; бюджет ≤10 с на объёме стенда, НФТ §4.7.1.5 п.1); блокировка записи не дольше миграции (НФТ п.2) — DDL транзакционен, миграция выполняется одной транзакцией (test_upgrade_downgrade_reupgrade). Формат записи — прецедент AH-297 (строка AC-4.1.1.6) |

## 4.7.2 Предпросмотр удаления проекта (AH-299)

| AC | Покрытие |
|---|---|
| AC-4.7.2.1 (семь чисел = прямому подсчёту) | tests/backend/test_delete_preview.py · test_ac_4_7_2_1_counts_match_direct_sql (:231) |
| AC-4.7.2.2 (четыре группы по случаю на группу; пусто → hasCrossProject=false) | tests/backend/test_delete_preview.py · test_cross_relations_outgoing_and_incoming (:354), test_story_children_outside (:392), test_tasks_in_outside_stories (:409), test_psi_links_bug_coverage_and_double_ref (:426), test_no_cross_project_empty_groups_flag_false (:472) |
| AC-4.7.2.3 (не меняет данные, не обращается к ФС) | tests/backend/test_delete_preview.py · test_preview_no_fs_and_no_writes (:506) |
| AC-4.7.2.4 (не UUID — 400; не найден — 400) | tests/backend/test_delete_preview.py · test_ac_4_7_2_4_not_uuid_400 (:557), test_ac_4_7_2_4_not_found_400 (:563) |
| AC-4.7.2.5 (НФТ 4.7.2.6: ≤500 мс, снимок до/после одинаков) | tests/backend/test_delete_preview.py · test_preview_under_500ms_on_filled_db (:572 — время ответа); снимок неизменности — test_preview_no_fs_and_no_writes (:506, число строк всех таблиц до/после) |

## 4.7.3 Сценарий удаления: стоп, экспорт, каскад (AH-300)

| AC | Покрытие |
|---|---|
| AC-4.7.3.1 (без подтверждения/с неверной мнемоникой — 400, данные целы) | tests/backend/test_project_delete_scenario.py · test_ac_4_7_3_1_no_confirm_400 (:418), test_ac_4_7_3_1_wrong_confirm_400 (:435) |
| AC-4.7.3.2 (связи без ack — 409; с ack — удаление) | tests/backend/test_project_delete_scenario.py · test_ac_4_7_3_2_cross_project_without_ack_409 (:455), test_ac_4_7_3_2_with_ack_deletes (:479) |
| AC-4.7.3.3 (идущий прогон: «прерван»/paused с временем, затем удаление; 200 с итогом и файлом) | tests/backend/test_project_delete_scenario.py · test_ac_4_7_3_3_active_run_stopped_then_deleted (:503) |
| AC-4.7.3.4 (демон не работает: 503 ≤76 с, проект на паузе «удаление проекта», записи целы) | tests/backend/test_project_delete_scenario.py · test_ac_4_7_3_4_daemon_down_503_project_paused (:532) |
| AC-4.7.3.5 (повтор после 503 завершается удалением) | tests/backend/test_project_delete_scenario.py · test_ac_4_7_3_5_repeat_after_503_deletes (:569) |
| AC-4.7.3.6 (файл экспорта: существует, JSON, шапка + все таблицы §8.2, числа = предпросмотру) | tests/backend/test_project_delete_scenario.py · test_ac_4_7_3_6_export_file_contents (:596); живой срез на стенде — evidence_stend.md §1 п.6 (22 таблицы, meta.counts = числам предпросмотра) |
| AC-4.7.3.7 (экспорт не записан — 500, проект и записи на месте) | tests/backend/test_project_delete_scenario.py · test_ac_4_7_3_7_export_failed_500_no_delete (:664) |
| AC-4.7.3.8 (после удаления нет записей каскада/уведомлений/ключа команд; мнемоника в запрещённых) | tests/backend/test_project_delete_scenario.py · test_ac_4_7_3_8_no_leftovers_mnemonic_dead (:690); + tests/backend/test_migrations.py · test_mnemonic_of_deleted_project_not_reusable (:234); + tests/backend/test_settings_rest.py · жизненный цикл (:194–240 — confirm «Для удаления введите мнемонику», dead-мнемоника) |
| AC-4.7.3.9 (Eve и журнал настроек целы; запись об удалении с автором и файлом) | tests/backend/test_project_delete_scenario_more.py · test_ac_4_7_3_9_eve_and_journal_intact (:51) |
| AC-4.7.3.10 (папка на диске, ветки task/<код>, документы передачи не тронуты) | tests/backend/test_project_delete_scenario_more.py · test_ac_4_7_3_10_disk_untouched (:96); на стенде — evidence_stend.md §1 п.10 (папка del4x осталась) |
| AC-4.7.3.11 (чужие задачи остались и отвязаны; хроника отвязки) | tests/backend/test_project_delete_scenario_more.py · test_ac_4_7_3_11_foreign_tasks_unlinked_with_chronicle (:139); **плюс проверка на стенде** — evidence_stend.md §1 п.1–4 |
| AC-4.7.3.12 (ошибка посреди удаления — откат, 500) | tests/backend/test_project_delete_scenario_more.py · test_ac_4_7_3_12_midway_error_rollback (:187) |
| AC-4.7.3.13 (НФТ 4.7.3.6: ≤40 с подтверждение/75 с предел, параллельные запросы ≤2 с, экспорт ≤60 с, файл ≤50 МБ) | tests/backend/test_project_delete_scenario_more.py · test_ac_4_7_3_13_parallel_request_not_blocked (:223 — ответ ≤2 с во время ожидания), test_ac_4_7_3_13_export_time_and_size (:246 — время и размер); подтверждение ≤40 с — замер в test_ac_4_7_3_3 (:503, живой прогон) |

## 5.4.1 Диалог удаления проекта (AH-301)

| AC | Покрытие |
|---|---|
| AC-5.4.1.1 («Удалить» открывает диалог; запроса до подтверждения нет) | frontend/src/tests/projectDelete.test.tsx · delete_button_opens_dialog_no_request_before_confirm (:118 — кнопка disabled до данных предпросмотра :128) |
| AC-5.4.1.2 (масштаб в диалоге = предпросмотру) | frontend/src/tests/projectDelete.test.tsx · :130 (7 чисел из предпросмотра в теле диалога, test preview_match внутри delete_button_opens_dialog…; e2e full-sweep тест 14 — предпросмотр перед подтверждением) |
| AC-5.4.1.3 (кнопка недоступна, пока мнемоника не совпала, регистр не учитывается) | frontend/src/tests/projectDelete.test.tsx · mnemonic_gate_case_insensitive (:141); e2e: frontend/e2e/full-sweep.spec.ts · :279–281 (неверная — disabled, верная — enabled) |
| AC-5.4.1.4 (связи: перечень по группам + обязательный переключатель; без связей — ни того, ни другого) | frontend/src/tests/projectDelete.test.tsx · cross_project_list_and_mandatory_toggle (:155), no_cross_project_no_toggle (:176) |
| AC-5.4.1.5 (этапы хода; диалог не закрывается до ответа) | frontend/src/tests/projectDelete.test.tsx · stages_shown_dialog_stays_open_until_response (:188) |
| AC-5.4.1.6 (успех: закрыт, проекта нет в списке, тост с именем файла) | frontend/src/tests/projectDelete.test.tsx · success_closes_dialog_toasts_export_file (:203) |
| AC-5.4.1.7 (503: текст и «Повторить»; проект в списке с меткой паузы и причиной) | frontend/src/tests/projectDelete.test.tsx · agents_not_stopped_503_retry_button_row_paused_label (:219), retry_after_503_honors_mnemonic_gate (:243) |
| AC-5.4.1.8 (строка списка: пауза время/автор/причина, значок пути) | frontend/src/tests/projectDelete.test.tsx · row_shows_pause_label_and_path_icon (:300) |
| AC-5.4.1.9 (e2e «Проекты» через диалог: создание — архив — удаление с мнемоникой) | frontend/e2e/full-sweep.spec.ts · тест 14 (:228) — 21/21 green на свежем dist (USE_PREVIEW=1, :4173; 812 мс, evidence_e2e.md) |
| AC-5.4.1.10 (НФТ 5.4.1.5: диалог ≤300 мс, выполнение ≤40 с) | **стенд/замер в e2e**: открытие диалога ≤300 мс — замер внутри теста 14 (812 мс общий шаг создания-удаления, диалог по клику; evidence_e2e.md); удаление пустого проекта через диалог — 423 мс (лимит 40 с). Формат — «проверка на стенде» с числами замера |

## Граница изменения (условие приёмки — вне AC задач)

| Проверка | Покрытие |
|---|---|
| AC-4.7.1.4 на стенде (чужие задачи не удаляются — живой сценарий удаления) | **проверка на стенде** 15.12.2026: песочный стек AH-302 (:22800, БД ai_harness_sandbox) — DEL4X/DEL5X, предпросмотр (7 чисел, 4 группы, hasCrossProject), DELETE {confirm, acknowledgeCrossProject} → 200; чужие DEL5X-1/2/3 живы, связи/истории отвязаны, хроника project_deleted, экспорт DEL4X_20261215_075306.json (22 таблицы), повтор DELETE 400, dead-мнемоника 400 — evidence_stend.md §1 (полный протокол) |
| AC-4.3.1.6 на стенде (нет процесса агента после остановок) | **проверка на стенде** 15.12.2026: `docker top ai-harness-daemon -o pid,ppid,etime,cmd` — только демон (python -m daemon.main) и активный прогон этой задачи; осиротевших claude-процессов нет; механика — daemon/runner/agent_runner.py:296 (aclose() в finally) — evidence_stend.md §2 |

## Сводка

- Р2: 34 AC — все с автотестом-носителем; «стенд» дополнительно: AC-4.7.1.4 (п.4),
  AC-4.7.3.6/.10/.11 (живой срез/диск/отвязка), НФТ AC-4.7.1.6 (замер 2.62 с),
  AC-5.4.1.10 (замер e2e), граница AC-4.3.1.6.
- Р1: 122/130 автотестами, 8 стенд — `.harness/plans/AH-297/coverage_map.md`.
- Аудит «старое поведение не закрепляется» (Р2-темы) — чист (evidence_audit.md §2):
  grep `только без задач|прерванных|interrupted_count` и расширенный по tests/ и
  frontend/src/tests — 0 фиксаций прежнего поведения; единственное совпадение —
  docstring фикстуры очистки (test_project_cascade_delete.py:61), не фиксатор.
