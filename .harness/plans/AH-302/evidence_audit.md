# AH-302 — аудит фиксаторов Р2 (чеклист №1) · 15.12.2026

## 1. Сверка носителей по таблице досье §3 — ВСЕ НА МЕСТЕ

| Носитель (досье §3) | Факт проверки |
|---|---|
| `tests/backend/test_project_cascade_delete.py:145` | `test_ac_4_7_1_1_project_delete_cascades_all_related_rows` ✓ |
| `…cascade_delete.py:318` | `test_ac_4_7_1_2_delete_bug_task_clears_psi_item_links` ✓ |
| `…cascade_delete.py:361` | `test_ac_4_7_1_3_catalog_matches_model_ondelete` ✓ |
| `…cascade_delete.py:407` | `test_ac_4_7_1_4_foreign_story_tasks_block_until_unlinked` ✓ |
| `tests/backend/test_migrations.py:154` | `test_upgrade_downgrade_reupgrade` (head → 0025 → 0024 → base → head) ✓ |
| `tests/backend/test_migrations.py:234` | `test_mnemonic_of_deleted_project_not_reusable` (dead_mnemonic) ✓ |
| `tests/backend/test_settings_rest.py:194` | `test_project_lifecycle` ✓ |
| `…test_settings_rest.py:230` | «Для удаления введите мнемонику» (confirm-гейт) ✓ |
| `…test_settings_rest.py:240` | «не переиспользуется» (dead-мнемоника после удаления) ✓ |
| `tests/backend/test_project_delete_scenario.py:418–690` | 10 тестов `test_ac_4_7_3_1…8` (вкл. no_confirm/wrong_confirm, ack 409/200, стоп активного прогона, daemon down 503, повтор после 503, экспорт, откат при ошибке экспорта, no_leftovers_mnemonic_dead) ✓ |
| `tests/backend/test_project_delete_scenario_more.py:51–246` | 6 тестов `test_ac_4_7_3_9…13` (Eve/журнал целы, диск не тронут, чужие задачи отвязаны с хроникой, откат, параллельный запрос, время/размер экспорта) ✓ |
| `tests/backend/test_delete_preview.py:231–563` | `test_ac_4_7_2_1_counts_match_direct_sql`, cross_relations, story_children, tasks_in_outside_stories, psi_links, no_cross_project_empty_groups, no_fs_no_writes, not_uuid_400, not_found_400, under_500ms ✓ |
| `frontend/e2e/full-sweep.spec.ts:228` | тест 14 «создание — архив — удаление через диалог с мнемоникой (AH-301)» ✓ |
| `…full-sweep.spec.ts:279–281` | мнемоника-гейт: неверная — disabled, верная — enabled (AC-5.4.1.3) ✓ |

Счёт по AC: 4.7.1.1–.6 (6), 4.7.2.1–.5 (5), 4.7.3.1–.13 (13, часть AC — двумя тестами),
5.4.1.1–.10 (10, e2e+компонентные) — все 34 AC Р2 имеют автотест-носитель.

## 2. Grep-аудит «старое поведение не закрепляется» — ЧИСТ

Паттерны `только без задач | прерванных | interrupted_count` (плюс расширенный
`удаление только | delete only empty | без задач`):
- `ai-harness/tests/` — 0 совпадений;
- `ai-harness/frontend/src/` — 0 совпадений;
- единственное совпадение по расширенному паттерну — docstring фикстуры
  `tests/backend/test_project_cascade_delete.py:61` («Тестовые проекты CD% без задач» —
  описание очистки тестовых данных, не фиксация старого поведения).

Дыр НЕ найдено → дозапись фиксаторов не требуется (правило досье §3).

## 3. Прогоны (чеклист №2–5) — 15.12.2026, ветка task/AH-302 (HEAD main 37ddd8e + досье)

- pytest tests/backend — **428 passed** за 80.42 с (EXIT=0; TEST_DATABASE_URL=
  postgresql+asyncpg://harness:harness@host.docker.internal:5433/ai_harness_test).
- pytest tests/daemon — **287 passed, 1 warning** за 62.05 с (EXIT=0; RuntimeWarning
  «coroutine fake_exec never awaited» в tests/daemon/test_stack_ops.py —
  известный шум тестовой заглушки, не падение).
- vitest `npm test` (frontend) — **23 файла, 191 тест passed** за 8.27 с (EXIT=0).
- e2e (свежий dist, USE_PREVIEW=1, :4173) — см. evidence_e2e.md (выполняется отдельным
  шагом; носитель AC-4.8.1.2 — full-sweep.spec.ts тест 14).
