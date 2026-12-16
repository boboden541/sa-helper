# AH-326 — Подготовка к ревью v2 (повторный цикл после НАХОДКА-1)

Дата: 2026-12-16 · Ревьюер-подготовщик (`review-preparation`) · Статус: review_ready
(возврат с «На тестирования» по qa_report v2). План повторного ревью: цикл v1
(review_prep.md, 14 пунктов — закрыты ревью v1, APPROVED) одобрил фикс v1;
qa_report v2 вернул задачу с единственной находкой НАХОДКА-1 (medium); dev v2
устранил её. Ревьюер проверяет дельту v2 и неизменность инвариантов v1.
Вердикты на этом статусе не выносятся — их выносит прогон «На ревью».

## 1. Объём ревью — дельта v2

Коммиты доработки (поверх отревьюенного v1; база дельты d0df2ef, HEAD 679a6e8):

| Коммит | Что |
|---|---|
| ec444ca | `test(daemon)` RED — `test_force_stop_handoff_cwd_converted_to_container_path` (tests/daemon/test_force_stop_handoff.py:298, +66) |
| c519099 | `fix(daemon)` — daemon/scheduler/stops.py: cwd force-ветки = `host_to_container(task_repo_root(...))` (+9/−5) |
| c4769ed | `docs(changelog)` — доработка дописана в существующую запись AH-326 (CHANGELOG.md:21) |
| ff97dcd, 679a6e8 | досье (dev_report_v2.md, review_prep_v2.md) |

**Не входит в ревью**: всё до d0df2ef — отревьюено циклом v1; handoff.py и
run.py в дельте НЕ меняются (приём-путь `_accept_stopped_run` не тронут — его
cwd приходит готовым из run.py:326, где host_to_container уже применён).

## 2. Суть дельты (что проверять)

- Было (НАХОДКА-1, qa_report v2): force-ветка передавала составителю запасного
  документа cwd = СЫРОЙ хост-путь `task_repo_root(project.path, task.repo_path)`;
  `project.path` в БД хранится «как на компьютере» (paths.py:3), в контейнере
  демона этого пути нет → git падал, мандатный факт СТ FNR_17 §4.3.3.2 п.8
  «Состояние рабочей копии» систематически деградировал до «неизвестно (git
  недоступен)» на стандартных ~-/Users-путях.
- Стало: `cwd = host_to_container(task_repo_root(project.path, task.repo_path))`
  (stops.py:225) — формула идентична файлу документа (`_document_path`,
  handoff.py:59) и cwd реального прогона (run.py:326).
- Безопасность конструкции: cwd вычисляется ВНЕ try/begin_nested
  (stops.py:225), но `host_to_container` и `task_repo_root` — чистые строковые
  функции без I/O, исключения гасятся внутри (`except (ValueError, OSError)`,
  paths.py:45) — закрытие прогона они сорвать не могут; сам git-вызов остался
  внутри savepoint, его сбой ловит `except Exception` (stops.py:243–249).
- Урок AH-303: cwd — готовая строка до входа в savepoint;
  task_id/task_code/agent_id по-прежнему сняты строками до begin_nested
  (stops.py:214–217); после отката ORM-атрибуты не читаются.

## 3. Smart-чеклист ревьюера — добавленные пункты №15–№21

# Дельта v2 — НАХОДКА-1

15. Объём дельты v2 ограничен коммитами доработки ec444ca/c519099/c4769ed: по
    коду меняются только daemon/scheduler/stops.py (cwd force-ветки, +9/−5),
    новый tests/daemon/test_force_stop_handoff.py (+66) и CHANGELOG.md (+6);
    handoff.py и run.py в дельте не тронуты, чужих изменений и sync-мержей
    после d0df2ef нет — сверка родословной `git log d0df2ef..HEAD` и
    `git diff --stat d0df2ef..HEAD`.
16. Фикс НАХОДКА-1 реализован по указанию тестировщика (qa_report v2): cwd
    составителя запасного документа в force-ветке —
    `host_to_container(task_repo_root(project.path, task.repo_path))`
    (stops.py:223–225), формула идентична файлу документа `_document_path`
    (handoff.py:57–59) и cwd прогона (run.py:326); сырой хост-путь в
    force-ветке больше не используется — проверка по диффу c519099.
17. Безопасность вычисления cwd вне try/except: `host_to_container` и
    `task_repo_root` — чистые строковые функции без I/O с внутренним гашением
    исключений (backend/src/infrastructure/paths.py:35–47, 50–57) — закрытие
    прогона нарушить не могут; git-вызов остаётся внутри savepoint, его сбой
    ловит `except Exception` (stops.py:243–249).
18. Урок AH-303 соблюдён в новой редакции: cwd — готовая строка до входа в
    begin_nested (stops.py:225); task_id/task_code/agent_id сняты строками до
    savepoint (stops.py:214–217); после отката savepoint ORM-атрибуты не
    читаются — except только log.warning с task_code/reason (stops.py:243–249).
19. Тест `test_force_stop_handoff_cwd_converted_to_container_path`
    (test_force_stop_handoff.py:298) содержателен и воспроизводит дефект:
    среда «как в демоне» (HARNESS_HOST_HOME/HARNESS_CONTAINER_HOME),
    project.path = хост-путь, репозиторий существует ТОЛЬКО по контейнерному
    пути; проверки — деградации «неизвестно (git недоступен)» нет, настоящий
    git-статус в документе («не отслеживаются 1», draft.py), файл
    `.harness/handoffs/<код>.md` по контейнерному пути равен телу записи;
    RED ec444ca падал ровно на дефакте.
20. Регресс на дельте v2: стоп-стек test_force_stop_handoff +
    test_handoff_document + test_tick_stops — 25 passed (+1 новый к 24); полный
    `pytest tests/daemon tests/backend` — без новых падений сверх 6
    наследованных baseline main (test_analysis_1111, test_flow_settings ×3,
    test_project_conveyor_state, test_tools_registry); ruff check чисто.
21. Инварианты ревью v1 не регрессировали и конвенции соблюдены: гвард
    `finished is None` (stops.py:180) и ФТ-ah-32 (stops.py:139) на месте,
    документ ДО `release_reservation` (stops.py:186→187), два места сохранения
    через `_save_handoff_document` с ветвлениями п.9/п.10, длины файлов < 800
    (stops.py 271, handoff.py 476, тест 356), CHANGELOG — доработка дописана в
    существующую запись AH-326 (CHANGELOG.md:21), СТ FNR_17 §4.3.3.2 /
    naming_conventions / .harness/stand.json не менялись.

## 4. Риски — пристальное внимание ревьюера

- **cwd вне try** (пункт 17): подтвердить по коду paths.py, что функции чистые
  (только env/строки/Path.resolve(strict=False)) — риск нулевой, но вынесен из
  защитного контура, поэтому проверяется явно.
- **Изоляция теста от окружения**: monkeypatch HARNESS_HOST_HOME/
  HARNESS_CONTAINER_HOME на tmp_path — убедиться, что тест не зависит от
  реальных путей контейнера агента и чистит за собой (finally `_finish`).
- **Приём-путь**: cwd приходит готовым из run.py:326 (уже конвертирован) — в
  дельте не менялся; регресс приёма покрыт test_handoff_document (AC-4.3.3.x).
- **Открытый пункт чеклиста тестировщика №8** (НАХОДКА-1, failed) закрывается
  повторным тестированием после ревью — не является блокером ревью.

## 5. Команды проверки (обновлено против v1)

Из `ai-harness/` (TEST_DATABASE_URL обязателен — из контейнера агента
localhost:5433 не открыт; тот же сервер, тест-БД):

```
TEST_DATABASE_URL=postgresql+asyncpg://harness:harness@host.docker.internal:5433/ai_harness_test \
  pytest tests/daemon/test_force_stop_handoff.py tests/daemon/test_handoff_document.py tests/daemon/test_tick_stops.py
# ожидание: 25 passed (было 24 в цикле v1 — +1 новый тест cwd)

TEST_DATABASE_URL=postgresql+asyncpg://harness:harness@host.docker.internal:5433/ai_harness_test \
  pytest tests/daemon tests/backend
# ожидание: без новых падений сверх 6 наследованных baseline main
```

`harness_check` — программная проверка сборки/тестов/линта перед переходом.

## 6. Итог подготовки

Постановка AH-326 остаётся покрытой пунктами v1 (все 14 закрыты ревью v1);
дельта v2 (устранение НАХОДКА-1) покрыта новыми пунктами №15–№21 от общего к
частному: объём → фикс → безопасность конструкции → AH-303 → тест → регресс →
инварианты/конвенции. Каждый пункт — проверяемое утверждение с адресом в коде.
Материалов для плана достаточно — переход `review_ready → in_review`
предлагается.
