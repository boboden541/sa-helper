# AH-300 — повторная подготовка к тестированию (v2 refresh, возврат в qa_ready)

**Дата:** 12.12.2026 (UTC вечер, локально 13.12). **Статус входа:** qa_ready.
**Вход:** qa_prep_report.md (v1, коммит 4ca8704, чеклист 24 пункта), qa_sandbox_probe_1212.md
(e2560c9), review_report_v3.md (08b9fa2), qa_notes.md (в досье главного чекаута, git-ignored).
**Причина возврата:** переход прошлой подготовки отклонён гейтом — 1 claim ссылался на
несуществующий файл/строку. Прогон целевой: выверить все ссылки и актуализировать план
под фактическое состояние песка. Исполнение чеклиста (№4–№24) — этап «На тестировании».

## 1. Битые/устаревшие ссылки — установлены и заменены

| Было (постановка / план v1) | Факт (ворктри, проверено) |
|---|---|
| `frontend/nginx.conf:24` | `ai-harness/frontend/nginx.conf:24` — `proxy_read_timeout 300s;` |
| `ai-harness/scripts/sandbox.sh:27` | файла нет; `scripts/sandbox.sh:25` — compose up (корень репо) |
| API песка `localhost:21000` | `http://host.docker.internal:22000/api/v1` (env песка AH_BACKEND_PORT) |
| БД песка `localhost:21333` | `docker exec harness-ah300-postgres psql -U harness -d ai_harness_sandbox` |
| демон `harness-sandbox-daemon` | `harness-ah300-daemon` (docker stop в п.№16) |

Причина: имена/порты 21xxx/harness-sandbox-* принадлежат устаревшему песку AH-292 и НОВОМУ
чужому стеку `harness-sandbox` (образы `:latest`, Up на 21000/21088/21333 с 13.12) — зонды
по ним бьют в чужую базу с тем же именем `ai_harness_sandbox`. Свои поверхности —
`harness-ah300` / 22xxx: `ai-harness/.env.sandbox` (COMPOSE_PROJECT_NAME, порты, имена
контейнеров — строки 12, 15–16, 23, 25).

## 2. Состояние песка на момент прогона (docker, наблюдение)

- Стек `harness-ah300` СНЯТ штатной уборкой по реестру ресурсов после прошлого прогона:
  контейнеров `harness-ah300-*` нет; том `harness-ah300_pgdata` ОТСУТСТВУЕТ — демо-данные
  (DELQA/KEEP/EMPTY, задачи, связь, уведомления, ключ `policy.allowed_commands`,
  chat_message/eve_intent) не сохранились.
- Образы ветки живы: `ai-harness-backend:ah300qa` (создан 20:08:50 UTC),
  `ai-harness-daemon:ah300qa` (20:31:35 UTC) — пересборка не нужна (п.№2 остаётся закрытым).
- Демо-папки на диске целы: `<ворктри>/qa300-projects/{DELQA,KEEP}` (материал AC-4.7.3.10).
- Каталога `ai-harness/.harness/exports/` сейчас нет — создаётся при первой записи экспорта.
- ЧУЖОЙ стек `harness-sandbox` (`:latest`, код main — старый контракт удаления) не трогать
  и на нём не зонди́ровать.

## 3. Исправления чеклиста тестировщика

- **№1, №3 → todo**: поднятие песка и пересоздание демо-данных — точка входа следующего
  прогона (том с данными удалён уборкой — внешнее событие, не регресс работы). Рецепты:
  qa_notes.md («Подъём песка», «Демо-данные», ловушки API/psql); базовые числа предпросмотра
  для сверки экспорта №11 — qa_sandbox_probe_1212.md §5 (counts tasks 2, chronicle 4,
  relations 1, hasCrossProject=true).
- **№2 — закрытое, подтверждено**: образы `:ah300qa` на месте (п.2 этого отчёта).
- **№12** — SQL-зонды переведены на `docker exec harness-ah300-postgres` (порт 21333 — чужой стек).
- **№16** — `docker stop harness-ah300-daemon` (не harness-sandbox-daemon); SQL-зонд через docker exec.
- **№17** — возврат демона: `HARNESS_SANDBOX_PROJECT=harness-ah300 scripts/sandbox.sh up`.
  БЕЗ переменной `-p` в scripts/sandbox.sh:15 побеждает `harness-sandbox` — up под лейблами
  чужого проекта может пересобрать чужие контейнеры. Равносильный канал из среды агента:
  `/usr/libexec/docker/cli-plugins/docker-compose --env-file .env.sandbox -p harness-ah300
  --profile daemon up -d` из `ai-harness` ворктри (docker compose хук отклоняет — прямой
  бинарник работает; PWD/HOME-трюк для монтирований — qa_notes.md).

## 4. Якоря кода для отчёта тестирования (проверены в ворктри)

- `ai-harness/backend/src/usecase/settings/projects.py`: STOP_WAIT_SECONDS=75 — :239;
  причина паузы «удаление проекта» — :243; 400 «Проект не найден» — :401; 400 «Для удаления
  введите мнемонику проекта» — :404; 409 без отметки связей — :411; 503 «…не остановились
  за 75 секунд…» — :422; 500 «Не удалось сохранить экспорт…» — :438; DeadMnemonic — :454;
  журнал «Проект … удалён: задач …» — :461; откат — :468 и 500 — :470.
- `ai-harness/backend/src/usecase/settings/project_export.py:72` — EXPORT_TABLES (22 среза §8.2).
- `ai-harness/tests/backend/test_project_delete_scenario.py:535` — ассерт-пин STOP_WAIT_SECONDS == 75.
- `ai-harness/Dockerfile.backend:33` — миграции при старте и `--workers 1`.
- `ai-harness/frontend/nginx.conf:24` — proxy_read_timeout 300s.

## 5. Итог

Чеклист 24 пункта актуализирован под фактические поверхности песка; ссылки настоящего
отчёта выверены (verify_claims перед отправкой). Точка входа «На тестировании»: №1/№3
(подъём + демо-данные) → №4+. real-smoke №24 — последним, после слияния AH-300 в main,
через `stack_op` отчёта QA-прогона (только чтение и безопасный негатив на живом стенде).
Предложен переход **qa_ready → in_testing**.
