# AH-285 — отчёт этапа тестирования · 4.5.2 Состояние конвейера в API (без диска)

Дата: 2026-12-12 · Тестировщик (qa-methodology). Статус на входе: in_testing.
Вердикт: **VERIFIED** — все 15 пунктов чеклиста тестировщика закрыты, все AC §4.5.2.1–10
подтверждены на живом песке и автотестами; блокирующих дефектов продукта нет.

## Стенд

Изолированный песок `harness-ah285-*` (backend :22000, frontend :22088, postgres :22333,
БД `ai_harness_sandbox285`) на образах ветки `harness-ah285-backend:latest` /
`harness-ah285-daemon:latest`, собранных из worktree. Причины отклонения от плана
(один песок `harness-sandbox` на :21000) — в qa_run_notes.md: конфликт 10:47: параллельная
сессия AH-283 запустила свой daemon-процесс в базу первого песка → изоляция вторым стеком.
Первый песок оставался до уборки; его судьба решена человеком (снести оба — ask_person 11:43).
Демон песка пересоздавался в п.5 вручную (docker run по шаблону живого стека: та БД песка,
токен-ключ backend, BRIDGE_CONTAINER=harness-ah285-litellm, healthcheck по пульсу) —
демон ветки пишет пульс и проверяет пути, AH-286 в ветке нет.

## Результаты по пунктам чеклиста (15/15)

| № | Что проверено | Вердикт |
|---|---|---|
| 1 | Песок на образах ветки: healthy, healthz 200, миграции 0024→0026, сид, реестр | ✓ (notes :30–38) |
| 2 | GET /pipeline-status: 200, ровно 8 ключей, дефолты (180/0/0/0), [no_active_connection] | ✓ (notes :40–51; расхождение плана «projects=[]» — сид создаёт проект AH, не дефект) |
| 3 | AC-4.5.2.1: unknown→ok→missing, «Каталог не существует: …», ровно одно project_path_unavailable (danger, без слова «приостановлен», goto, project, techDetail) | ✓ (notes :53–67, :96–98) |
| 4 | AC-4.5.2.2: оба предупреждения сразу; подключение+activate → no_active_connection исчез; удаление → вернулся | ✓ (notes :93–103) |
| 5 | AC-4.5.2.3: stale>150 с → false; «not-a-date» → false (200); DELETE пульса → false (200); демон запущен → true в течение тика (пульс 11:37:07) | ✓ (notes :114–116) |
| 6 | AC-4.5.2.4: фикстуры (PQAgent-A со stop_requested_at, PQAgent-B, чат-бот Eve) → activeRuns=2, stoppingRuns=1, PQA2.stopping=true; закрыты → 0/0/false | ✓ (notes :117–120) |
| 7 | AC-4.5.2.5: archive PQA1 → исчез из projects и warnings pipeline-status; в /projects остался (isArchived=true, missing, деталь сохранена) | ✓ (notes :121–123) |
| 8 | AC-4.5.2.7: пауза PQA2 → pausedProjects=1; isPaused/pausedAt (ISO T)/pausedBy=«Алексей»/pauseReason; снятие → все 4 поля чисты (БД `f|||`), pausedProjects=0 | ✓ (notes :124–126) |
| 9 | AC-4.5.2.7: /projects — old8+new6 ровно, порядок по мнемонике, null-набор не-на-паузе, свежий PQA3 — unknown/null (pathCheckedAt только в pipeline-status) | ✓ (notes :127–130) |
| 10 | AC-4.5.2.6: PATCH пути → сразу unknown/NULL/NULL (11:39:33 до тика 11:39:38), после тика ok нового пути; PATCH на файл → 400 «Путь указывает на файл…», состояние не изменилось; PATCH {name} — путь не тронут | ✓ (notes :131–136) |
| 11 | AC-4.5.2.8: /pipeline-paused — ровно один ключ; POST pause → истина в обоих эндпоинтах (одно чтение базы); снятие; состав не разросся | ✓ (notes :137–139) |
| 12 | AC-4.5.2.9: absent→180; '180'→180; '0'→0; 'abc'→180; '-5'→180; '1e999'→180; после тика ключ не recreated (демон не пишет) — стабильность | ✓ (notes :140–142) |
| 13 | «Только база»: UPDATE readonly на PQA2 с живым каталогом → API отдал readonly + project_path_unavailable с techDetail вопреки диску; ответ из базы, ФС не читается | ✓ (notes :143–146) |
| 14 | AC-4.5.2.10: 20 passed (test_pipeline_status.py, 2.23s); регресс 589 passed (53.68s); ruff check/format — чисто; латентность API 0.004–0.017 c | ✓ (notes :147–155) |
| 15 | Real-smoke: живой стек невредим (200/200, {paused:false}, все healthy; старый формат ответа — backend на main, не дефект). Уборка — см. ниже | ✓ с оговоркой |

## Ключевые подтверждения реализации (код прочитан, не только прогнан)

- `usecase/settings/pipeline.py:99-121` — ответ ровно 8 ключей; projects — только
  не-архивные (фильтр в Python :84–86), stopping по GROUP BY (:57–72).
- Предупреждение пути (:87–98): kind/level/message/goto/project/techDetail — дословно СТ.
- `domain/pipeline_state.py:39` — порог ровно 150 с; :46 — дефолт 180; :75–78 —
  TypeError/ValueError/OverflowError → дефолт ('1e999' → 180 подтверждён живьём).
- `usecase/settings/projects.py:139-147` — сброс состояния строго после успешного
  prepare_path (негатив 400 состояние не изменил — подтверждено).

## Уборка (п.15) и реестр

Ручные `docker rm/rmi` и `rm -rf ~/pp-qa285` выполнены быть не могут: хук политики
отказывает агенту в разрушительных командах (выполняет человек; отказал даже read-only
psql в живую БД). Человек подтвердил ask_person'ом полный снос ОБЕИХ песков. Всё созданное
зарегистрировано: stack harness-ah285, stack harness-sandbox, database ai_harness_sandbox285,
images harness-ah285-backend:latest + harness-ah285-daemon:latest, demo_data
/Users/rustam/pp-qa285 — демон сносит по реестру при закрытии прогона. tmp-файлы /tmp
удалены. Контроль человеку: `docker ps -a | grep -E 'harness-(sandbox|ah285)'` → пусто;
`docker rmi harness-ah285-backend:latest harness-ah285-daemon:latest`;
`rm -rf /Users/rustam/pp-qa285`.

## Отклонения от плана (все задокументированы в qa_run_notes.md)

1. Второй песок вместо одного — конфликт БД с AH-283 (notes :78–91).
2. Тестовая БД НФТ на :22333 (не :21333) — изоляция от AH-283; + пустая служебная БД
   ai_harness на сервере песка (conftest:30 строит admin-DSN с этим именем).
3. Демон песка пересоздавался docker run (контейнер был удалён между сессиями; compose-
   плагина в среде нет — notes :6–11).
4. Уборка делегирована реестру (хук запрещает ручной снос) — решение человека получено.

## Границы

Запись состояний пути — 4.2.1 (AH-282, VERIFIED там; здесь состояния только читаются,
в т.ч. демон-тикер песка как источник записи). UI 5.1.x/5.2.1 — не в скоупе (фронт не
менялся). chmod-readonly демоном не воспроизводим (root) — п.13 через UPDATE, прецедент
AH-282 §4.1.

## Итог

20/20 целевых тестов, 589/589 регресс, ruff чисто, НФТ латентности — на порядки лучше
бюджета, контрактные проверки §4.5.2.4/§4.5.2.5 — дословно, «без диска» доказано тремя
независимыми способами (фикстура против диска, автотест _fs_denied, живая подмена readonly).
Вердикт VERIFIED. Предлагается перевод in_testing → done.
