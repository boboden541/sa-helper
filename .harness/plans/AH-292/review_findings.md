# AH-292 — находки ревью (рабочий файл, обновается по ходу прогона)

Дата: 2026-12-12 · Ревьюер · Вход: диф `a822b68...fff765e` (`main...task/AH-292`).

## Проверено кодом (по пунктам чеклиста reviewer)

- №1 ✅ Прямой upsert AppSetting в ветке pipeline_pause удалён (старый код `eve.py:615-627`
  в a822b68: `sa.select(AppSetting)... row.value = val`); новый код — вызовы
  `pipeline_uc.pause` / `projects_uc.set_paused` (eve.py:650-667). Единственная работа
  с AppSetting в ветке — ЧТЕНИЕ `daemon.stop_grace_seconds` (eve.py:673).
- №2 ✅ AC-4.6.1.1: сценарий ставит флаг + журнал `record_and_commit` (pipeline.py:139-168);
  тест test_eve_pause.py:155-200 — флаг "true", журнал с who="Алексей", entity="flow",
  finished_at/outcome None, reserved_by не тронут, chat_message записан.
- №3 ✅ AC-4.6.1.2: только целевой проект (4 поля, eve.py:659-661 → projects.py:193-206),
  нормализация `.upper()` в propose_intent (eve_agent.py) и в ветке (eve.py:652);
  тест 206-248 — other не тронут, флаг None.
- №4 ✅ AC-4.6.1.3: отказ ДО register_intent (propose_intent: eve_agent.py, проверка
  `unknown_project_reply` на своей сессии до register_intent); повторно в ветке
  (eve.py:653-657); текст ровно «Проект <МНЕМОНИКА> не найден» (без точки); тест 254-294 —
  registered == [], eve_intent_left == 0, журнал не пишется.
- №5 ✅ AC-4.6.1.5: ответ «… Прогонов к остановке: N, ожидание до M мин.» —
  eve.py:670-677, N = res["stopRequested"], M = ceil(stop_grace_seconds(raw)/60);
  при снятии (paused=False) счётчик не выводится (guard `if paused:`); тест 361-377.
- №6 ✅ AC-4.6.1.6: снятие обоих видов — те же сценарии с paused=False; 4 поля проекта
  очищены согласованно (projects.py:199-206, ck_project_pause_state); тест 383-428.
- №7 ✅ AC-4.6.1.4: projects_status (eve_agent.py:295-344) — snap из projects_snapshot()
  → pipeline.status (4.5.2); прежние ключи сохранены (pipeline_paused, active_runs,
  projects), новые: daemon_alive, stopping_runs, paused_projects, stop_grace_seconds,
  project_states; тест 300-355.
- №8 ✅ _system_context (eve.py:226-256) — тот же источник (строка конвейера + пометки
  проектов «на паузе»/«путь недоступен»/«останавливается»; архивные — без пометок,
  как и в снимке 4.5.2). Своих SQL к daemon.paused/пульсу в Eve НЕ осталось (grep:
  единственное упоминание — чтение grace в eve.py:673 и комментарии).
- №9 ✅ DomainError ловится (eve.py:668-669) → «Не получилось: …»; причина >500 —
  отказ ДО мутаций в обоих сценариях (pipeline.py:136-137, projects.py:189-191),
  грязного состояния нет; chat_message пишется после (eve.py:685-690) в любом пути.
- №10 ✅ pop_intent удаляет и КОММИТИТ намерение ДО _confirm_intent (eve_intents.py:60-61,
  вызов eve.py:66-70); record_and_commit сценариев коммитит посреди ветки — намерение
  уже не восстановить, ответ записан после; резерв/прогоны ветка не трогает (тест №2).
- №11 ✅ Нормализация согласована (.upper() в двух местах; отсутствие project →
  глобальная пауза — пустая строка отфильтрована ещё в propose_intent `if args.get(key)`).
  `bool(args.get("paused", True))` — pre-existing (строка 1:1 перенесена из старого
  propose_action), схема объявляет paused: bool → риск строки «false» теоретический.
- №12 ✅ Границы: delete_project в assistant отсутствует (grep пуст); диф — только
  eve.py, eve_agent.py, test_eve_pause.py, CHANGELOG (+документы досье); print/breakpoint/
  TODO в дифе нет.
- №13 ✅ Рефакторинг поведение-сохраняющий: программная вычитка тела старого
  propose_action против нового propose_intent — совпадает 1:1 (проверка вида, ключи,
  алиасы типов, валидации, register_intent, текст ответа); отличия только требуемые:
  +.upper() мнемоники, +проверка проекта до записи; схема: paused был, добавлены
  project/reason (eve_agent.py:358-367).
- №14 ✅ 6 тестов, имена = карта AC досье §10 (155/206/254/300/361/383); проверки
  содержательные (журнал+автор, инвариант «только цель», отказ без записи намерения,
  снимок по базе с инвариантом pausedProjects, содержимое ответа); чужие тесты не тронуты
  (диф — только новый файл).
- №15 ✅ Гигиена: app_setting/project не в TRUNCATE (conftest.py:85-91) — тесты снимают
  ключи демона сами (_clear_daemon_keys в начале и конце каждого теста, 100/156/207/255/
  302/362/371/377/396/428); уборка паузы цели в AC-4.6.1.2 (248); SDK не требуется —
  модульные помощники (eve_agent импортируется без claude_agent_sdk: SDK-импорты
  отложены в функции); conftest ставит DATABASE_URL=TEST_URL → своя сессия
  propose_intent смотрит в ту же тестовую БД (conftest.py:26).
- №16 ⏳ Гейты: ruff check/format — чисто; check_file_length — ок (eve.py РОВНО 800/800
  по splitlines — не 799, как в dev_report: добавление строки сломает гейт);
  check_status_literals — ок. Полный pytest — прогон запущен (идёт). CHANGELOG —
  раздел по образцу соседних FNR_17 (+29 строк). Русские тексты в стиле соседних веток.

## Оценка спорных мест (подтверждена)

1. **Точечное чтение grace (eve.py:673)** — приемлемо: контракт «один источник» (досье §4)
   писан для СНИМКА (паузы/пульс/пути), а не для ответа; арифметика та же функция домена,
   что в 4.5.2 (pipeline.py:107); альтернатива — 5 лишних запросов коллектора ради числа.
   Отмечу как advisory-наблюдение, не находка.
2. **bool-коэрция paused (eve_agent.py)** — pre-existing, перенесена 1:1, вне постановки.
   Advisory (nit), фикс вне этой задачи.
3. **Ответ «Проект X не найден» в верхнем регистре** — постановка регистр не уточняет;
   тест закрепляет upper — принято как канон (нормализация к единому виду, поиск идёт
   по upper).
4. **eve.py 800/800** — уточнение к dev_report (там 799): реально ровно на лимите;
   гейт проходит, но любой «+1 строка» сломает check_file_length. Найдок не создаёт
   (правки ревью не требуются).

## Прогоны (финал, полный вывод — gates_output.txt)

- GREEN: test_eve_pause.py — 6/6 passed (код ветки).
- RED: на коде a822b68 (подмена eve.py/eve_agent.py, восстановлено) — 6 failed:
  тесты не фиктивные, падают на старом коде.
- Регресс: полный pytest tests — 638 passed / 0 failed (совпало с dev_report).
- Гейты: ruff check/format чисто; check_file_length ок — eve.py РОВНО 800/800
  (не 799, как в dev_report); check_status_literals ок; check_claude_content ок.

## Вердикт (финал)

**APPROVED** — блокирующих находок нет. Advisory 2: (1) bool-коэрция paused —
pre-existing (eve_agent.py:127, перенесена 1:1 из a822b68), вне скоупа;
(2) точечное чтение grace (eve.py:673) — допустимая трактовка контракта «один
источник» (контракт писан для снимка; арифметика — та же функция домена, что
в 4.5.2). Nit к документации: dev_report называет eve.py «799/800» — по факту
800/800, линнейка исчерпана полностью. Чеклист ревьюера 16/16 закрыт →
предложен переход in_review → qa_ready. Итоговый отчёт — review_report.md
(в ветке и зеркалом в главном чекауте).
