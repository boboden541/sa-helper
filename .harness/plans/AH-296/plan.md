# AH-296 — план · СТ FNR_17 §5.3.1 «Блок „Передача работы" в карточке»

Дата: 2026-12-11 · Планировщик · Досье: `.harness/plans/AH-296/dossier.md`.

## 1. Цель одной строкой

В карточке задачи (drawer и полная страница) появляется блок «Передача работы»:
версии handoff-документа из готового `GET /api/v1/tasks/{code}/artifacts/handoff`,
последняя раскрыта, прежние свёрнуты, у каждой время создания; блок скрыт, пока
документов нет, и появляется ≤2 с после закрытия остановленного прогона.

## 2. Объём

- **Атомарная задача** — подзадач нет, DAG не строится. Один новый файл кода:
  `ai-harness/frontend/src/features/task-card/parts/HandoffBlock.tsx`; правка
  встраивания: `ai-harness/frontend/src/features/task-card/TaskView.tsx`
  (импорт + вызов в `flow`). Один новый тестовый файл:
  `ai-harness/frontend/src/tests/handoff.test.tsx`.
- API, демон, схема, клиент `client.ts` — НЕ трогаются (всё готово AH-280/288/291:
  GET handoff читается, POST запрещён, шапка демона в тексте документа).

## 3. Шаги (TDD)

1. **Red:** тесты AC-5.3.1.1…6 в `frontend/src/tests/handoff.test.tsx` —
   мок `api.artifact`, stub EventSource (образец — `runlog.test.tsx:14-31`);
   имена тестов: `two_versions_latest_open_previous_collapsed`,
   `no_documents_no_block`, `daemon_header_shown_as_text`,
   `live_run_finish_triggers_reload`, `max_length_20000_renders`.
2. **Green:** `HandoffBlock.tsx` — загрузка `api.artifact(code, 'handoff')`,
   `null` при пустом списке, версии `<details className="tech">` (последняя
   `open`), summary с временем как в ArtifactBlock:17, тело `<pre>{bodyMd}</pre>`;
   live-сигнал — `useRef` на предыдущий `liveRun`, переход «был → нет» →
   перезагрузка (решения — dossier §5).
3. **Встраивание:** TaskView.tsx — импорт HandoffBlock, вызов в `flow` после
   блоков отчётов и перед `CommentsBlock` (`<HandoffBlock code={code} liveRun={liveRun} />`).
4. **Регресс:** полный `npm test` в ai-harness/frontend зелёный
   (taskcard/collapse/questions/runlog не задеты); `npm run build`; `npm run lint`.
5. **CHANGELOG.md + коммит** `feat(frontend): ... (AH-296, СТ FNR_17 §5.3.1)`.

## 4. Тестовый стенд

Манифест `ai-harness/.harness/stand.json` существует (backend :8000, frontend :8088,
postgres :5433 — self-hosted исключение). Задача портов/эндпоинтов/схем не меняет —
используется готовый GET; правка stand.json не требуется (dossier §6).

## 5. Риски и границы

- Live-путь опирается на существующий SSE карточки (тик 1.5 с, `event: run` `{}` при
  закрытии) — отдельный поллинг не вводить (dossier §7).
- `<details open>` в jsdom проверяется атрибутом, не визуальным поведением.
- Границы: запись handoff — демон §4.3.3 (готово), вид в API — §4.5.3 (готово),
  handoff в контексте агента — §4.3.4 (другая задача).

## 6. Карта AC

| AC | Тест (имя) | Пункт чеклиста |
|---|---|---|
| AC-5.3.1.1 | `two_versions_latest_open_previous_collapsed` | 1, 5 |
| AC-5.3.1.2 | `no_documents_no_block` | 2, 5 |
| AC-5.3.1.3 | `daemon_header_shown_as_text` | 3, 5 |
| AC-5.3.1.4 | `live_run_finish_triggers_reload` | 4, 5 |
| AC-5.3.1.5 | `no_documents_no_block` (перехват не пишет handoff — AH-288) | 2, 5 |
| AC-5.3.1.6 | `max_length_20000_renders` | 3, 5 |
