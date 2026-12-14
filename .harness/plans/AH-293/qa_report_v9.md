# AH-293 — qa_report v9 — контрольный QA-раунд 7 (VERIFIED)

Дата: 14.12.2026 · Тестировщик (`qa-methodology`) · Ветка `task/AH-293`, HEAD `1d08990`
(догон main `7e9c147` + docs). Функциональные носители AC не менялись с VERIFIED-раунда 6
(qa_report v7, `47f36cc`); раунд — контрольный контур qa_prep_v5, пункты №33–№38.

**Вердикт: VERIFIED — все шесть пунктов чеклиста выполнены, падений с продуктовым
ассертом в носителях AC нет, живой стек не мутирован. Предлагается done.**

## Догоны main перед прогоном (директива прицельного перепрогона)

main ушёл вперёд на loop-watchdog (`4fa8123` + merge `7e9c147`) ещё при подготовке
раунда. `git merge main` → **`1d08990`**, конфликтов нет: пересечение дельт
`aa4d47c..HEAD` × `aa4d47c..main` **пусто** (ветка — docs+frontend, main — backend/daemon
loop-watchdog: 8 файлов). Барьер чистоты главного чекаута снялся сам в третий раз —
автор закоммитил WIP loop-watchdog и слил в main: `git status --porcelain` главного
чекаута пуст на `main @ 7e9c147`. `git merge-base --is-ancestor main HEAD` → да:
**done-merge будет fast-forward**. Санити принесённых py-файлов: py_compile 8 файлов OK.
Методическая заметка: первая проверка пересечения была выполнена ошибочно в главном
чекауте (там HEAD = main tip, обе стороны сравнения совпали) — перепроверена из worktree,
результат «пусто» подтверждён.

## №33 — подъём песка, сценарий B — ВЫПОЛНЕН

1. **Оба образа пересобраны из worktree HEAD `1d08990`** (не тегировать чужие
   `ai-harness-*:latest` — они перебиты чужой сборкой loop-watchdog 08:2x):
   `docker build -f ai-harness/Dockerfile.backend -t harness-ah293-backend:latest ai-harness`
   exit 0 (медленно — деградация pypi, pip пробился ретраями; последний слой
   claude-agent-sdk) и `Dockerfile.daemon` → `harness-ah293-daemon:latest` exit 0
   (слой playwright/chromium — из кеша раунда 6). След остановленного прогона
   («пауза конвейера» в хронике): backend-образ был перебит 08:1x, daemon оставался
   19-часовой — оба перетегированы моей сборкой.
2. `bash .harness/plans/AH-293/qa/round3_setup.sh`: postgres **healthy** (том
   `harness-ah293_pgdata`), backend healthz **200**, **WARN про пустой ключ нет**
   (ключ прочитан из живого .env, фолбэк не понадобился); БД: actors=25,
   projects=12 (осадок смоуков раундов 3–6 — больше «projects=2» из qa_prep_v5,
   ожидаемый дрейф данных, не дефект); pipeline-status песка: **paused=false,
   daemonAlive=true, activeRuns=0**.
3. **Авто-миграция на засеянной БД подтверждена** логом backend:
   `Running upgrade 0028 -> 0029, Печать верификации дельты…` (ожидание пункта) и,
   как следствие догона, `Running upgrade 0029 -> 0030, Дозор циклов…` — обе строки
   до старта uvicorn (Dockerfile.backend:33 — `alembic upgrade head` в CMD).
   Отказа старта backend на 0029/0030 нет.
4. Форвардер `node qa/port8000-forward.mjs` (PID 2655) и preview `USE_PREVIEW=1
   npm run preview` (PID 2681, build 1.27 с, известный чанк-warning) подняты; по
   завершении прогонов остановлены по PID (потомки npm/sh/vite добиты по /proc).
5. Оракулы: GET `127.0.0.1:8000/api/v1/pipeline-status` (через форвардер) → **200,
   paused=false, daemonAlive=true, activeRuns=0**; **422-контроль**: POST `broken`
   напрямую `host.docker.internal:24000/api/v1/pipeline-pause` → **422 json_invalid**
   (образ несёт pause-маршруты — пересборка состоялась); GET `:4173/api/v1/pipeline-status`
   → 200; GET `:4173/` → 200.
6. resource_register: **7 записей** — stack `harness-ah293`, контейнеры
   postgres/backend/litellm/daemon, образы backend/daemon (тома и сеть существовали
   до раунда, не регистрировались как новые).

## №34 — pipeline-button.spec.ts на песке — 13 passed / 13

`PLAYWRIGHT_BASE_URL=http://localhost:4173 USE_PREVIEW=1 npx playwright test
pipeline-button.spec.ts` → **13 passed (2.9s)**, ноль падений. Оба диалоговых теста
зелёные: «подтверждение называет N и M; после ответа кнопка сразу "пауза" (мок)»
и «снятие паузы предупреждает, что паузы проектов останутся (мок)» — тексты
подтверждений живы в оболочке с закоммиченным диалогом AH-301. Таймаутов
beforeAll/afterAll спеки (U-d17dd170) не возникло ни в этом прогоне, ни в №35.

## №35 — стабильность моков — 30 passed / 30, оракул флака чист

`--grep 'мок' --repeat-each=5` → **30 passed (2.4s)**, exit 0 (6 мок-тестов ×5).
`grep -c 'Expected "running", Received "paused"'` → **0 вхождений**. Повтор
не потребовался (хук-таймаутов не было).

## №36 — смоук остальных 8 e2e-файлов — регресса дельты нет

Два прогона (первый 23 passed / 7 failed / 16 did not run; повтор падших спек
37 passed / 4 failed). Классификация семей (числа не сверялись дословно — дрейф
U-aa7d9582):

| Семья (симптом) | Прогоны | Классификация |
|---|---|---|
| story-dnd:23 — fitBoardInView «центр источника не доступен указателю» (sandbox.ts:214) | 2/2 | известная v7 — инфраструктура dnd-помощника |
| dnd:22 — Expected "todo", Received "pending" (предикат API 8 с) | 2/2 | известный дрейф U-aa7d9582 (в прошлых раундах — таймауты dnd:22) |
| column-dnd:113 AC-T3-1/2/3 — Expected 16, Received 14 (порядок колонок) | 1/2 | известная раунда 4 (UUID-порядок); board-columns AC-T6-1 в этом раунде **зелёный** |
| full-sweep 04 «Карточка» — waitForSelector('.card') 10 с; 05 — beforeAll timeout 30 с (createSandboxProject), 06/07 — did not run | 1/2, на повторе зелёные | известные семьи «Карточка» (данные БД) + флак хуков |
| scenarios:44 — `.drawer.show .md h1` не найден (5 с) | 1/2, **на повторе зелёный** | дрейф/тайминг; в известных списках раундов 4/6 отсутствовал — новым продуктом не подтверждён |
| collapsed-canceled AC-T5-6/7 — «Отменено» в правке — обычная колонка (каскад) | 1/2, **на повторе зелёные** | известная семья раунда 4 (данные сидов), в v7 была 0 падений — дрейф U-aa7d9582 |
| full-sweep:228 «14 Проекты: удаление» — strict mode: 2 строки «E2E Проект» (proj-arch) | 1/2 | **предсказанное qa_prep_v5 изменение симптома семьи AH-301**: в v7 был DELETE без confirm-тела (диалог не закоммичен); теперь диалог AH-301 в коде, guard-симптом исчез; падение — строгая мода на осадке не удалившихся «E2E Проект» прошлых прогонов — сторона AH-301/данных, не дельта AH-293 |

**Новой семьи с продуктовым ассертом в носителях AC нет**: носители AC AH-293
(pipeline-button.spec.ts) — 13/13 и 30/30 моков зелёные на обоих прогонах. Падения —
в носителях чужих задач (AH-185…192, AH-301) и классифицированы по известным семьям.

## №37 — гейты и контроль мутаций — ВЫПОЛНЕН

| Гейт | Результат | Базлайн qa_prep_v5 |
|---|---|---|
| `npm test` (vitest) | **177 passed / 22 файла** (pipelineButton — 27 it, projectDelete — 11 it) | 177 / 22 — совпадает |
| `npm run lint` | чисто (exit 0) | совпадает |
| `npm run build` | OK (1.03 с; известный чанк-warning) | совпадает |
| GET pipeline-status песка ПОСЛЕ всех e2e | **paused=false, daemonAlive=true, activeRuns=0** | afterAll-восстановление спеки работает |

`harness_check`: «Проверки не настроены (.harness/checks.json)» — гейты командами,
как во всех раундах. Изоляция: в логе backend песка 3 POST `/pipeline-pause`
(мутации e2e), в live-стеке мутирующих вызовов не было (см. №38).

## №38 — real-smoke живого стека и снос песка — ВЫПОЛНЕН

1. **До работ**: GET `host.docker.internal:8000/api/v1/pipeline-status` → 200
   `{paused=false, daemonAlive=true, activeRuns=3, stopGraceSeconds=180}`;
   `:8088` → 200. Сохранено `qa/probes/round7_live_before.json` (08:25).
2. **После №33–№37**: те же GET → 200 и `paused=false` — живой стек не мутирован;
   paused/daemonAlive/pausedProjects/stoppingRuns совпали с базлайном попарно
   (False→False, True→True, 0→0, 0→0); activeRuns 3→3 (числу не сверялся).
   Сохранено `qa/probes/round7_live_after.json`. Вся работа с живым стеком — только GET.
3. **Снос песка**: preview и форвардер остановлены по PID (2681/2655 + потомки
   2682/2693/2694 по /proc; при поиске обнаружен и НЕ тронут чужой preview AH-301
   :4290 — сессия соседней задачи); контейнеры `docker stop` + `docker rm`
   (postgres/backend/litellm/daemon) — контейнеров ah293 больше нет. Сеть
   `harness-ah293_default` и тома `harness-ah293_pgdata`/`_bridge` **оставлены
   зарегистрированными** (уборка демоном по реестру; тома руками не удалялись,
   `sandbox.sh down` не использовался). Финальная проба живого стека: paused=false,
   daemonAlive=true, :8088 → 200.

## Находки

Blocking: нет. Advisory: нет.

Методическая (исправлена в ходе раунда): пересечение дельт сначала было посчитано
в главном чекауте (HEAD там = main tip) и дало ложное «полное пересечение» —
перепроверено из worktree, истинное пересечение пусто. На выводы раунда не повлияло
(догон выполнен без конфликтов, все гейты на смерженном HEAD).

## Границы и оговорки

- БД песка несёт осадок смоуков (projects=12, 2× «E2E Проект» archived) — базлайн
  paused=false от этого не зависит; данные — граница AH-284/285.
- Сборка образов шла на деградировавшем pypi (pip-ретраи, десятки минут на слой) —
  обе сборки завершились exit 0; в артефакты не влияет.
- След остановленного («пауза конвейера») прогона: перебитый backend-образ песка —
  перетегирован моей сборкой из HEAD `1d08990`; чужие preview (:4290) и образы
  `ai-harness-*:latest` не тронуты.

## Переход

`in_testing → done`: носители AC не менялись с VERIFIED v7/APPROVED-ревью (47f36cc);
контрольный контур раунда 7 зелёный (13/13, моки 30/30, гейты 177/22 + lint + build,
живой стек не мутирован); догоны main выполнены (`1d08990`), main — предок HEAD,
главный чекаут чист → слияние демона при done — fast-forward. Рабочая копия ветки
после docs-коммита чиста.
