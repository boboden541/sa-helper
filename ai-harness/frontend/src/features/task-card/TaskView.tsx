// Карточка задачи — DOM design_mockup/app.js:1018-1148 (drawer + полная страница):
// task-head (tcode, h2, pencil), meta-row (st-chip, prio, story-link, даты, тип+агент),
// теги, callouts модерации/блокировки, trans + trans-reasons, desc-view .md / editbar,
// чеклисты .cl с .cbx/.badge/.cl-x и текстовым режимом .cl-text, ПСИ .psi-doc,
// force details, хроники .chron-tabs/.chron-row/.evt/.tech.
// Каркас (TaskView/TaskDrawer/TaskFullPage/TaskBody) здесь; подкомпоненты — в parts/*.

import { useEffect, useState, type PointerEvent as RPointerEvent } from 'react'
import { api, type TaskCard } from '../../api/client'
import type { ChecklistLine } from '../../shared/checklist'
import { S_LABEL } from '../../shared/refs'
import { XIcon } from '../../shared/chips'
import { toast } from '../../shared/toast'
import { TaskHead } from './parts/TaskHead'
import { TransBlock } from './parts/TransBlock'
import { DescBlock } from './parts/DescBlock'
import { AttachmentsBlock } from './parts/AttachmentsBlock'
import { ChecklistBlock } from './parts/ChecklistBlock'
import { PsiBlock } from './parts/PsiBlock'
import { ChronicleBlock } from './parts/ChronicleBlock'
import { ArtifactBlock } from './parts/ArtifactBlock'
import { HandoffBlock } from './parts/HandoffBlock'
import { CommentsBlock } from './parts/CommentsBlock'
import { RelationsBlock } from './parts/RelationsBlock'
import { QuestionsBlock } from './parts/QuestionsBlock'
import { WaitingBlock } from './parts/WaitingBlock'
import { ChecksBlock } from './parts/ChecksBlock'
import type { ChronicleItem, LiveRun } from './parts/common'

// «Перевести вручную…» из блока «Ждёт вас» — раскрыть форс-переход в TransBlock
function openForce(code: string) {
  const el = document.getElementById(`force-${code}`) as HTMLDetailsElement | null
  if (!el) return
  el.open = true
  el.scrollIntoView?.({ behavior: 'smooth', block: 'center' })
}

function useTaskCode(): string | null {
  const hash = window.location.hash.replace(/^#/, '')
  const m = hash.match(/^([A-Za-z]{2,10}-\d+)/)
  return m ? m[1].toUpperCase() : null
}

export function TaskView() {
  const code = useTaskCode()
  const [page, setPage] = useState(window.location.hash.endsWith('/page'))
  useEffect(() => {
    const onHash = () => setPage(window.location.hash.endsWith('/page'))
    window.addEventListener('hashchange', onHash)
    return () => window.removeEventListener('hashchange', onHash)
  }, [])
  if (!code) return <div className="empty"><b>Задача не открыта</b>выберите задачу на доске или в поиске</div>
  return page
    ? <TaskFullPage code={code} />
    : <TaskDrawer code={code} />
}

const DRAWER_W_KEY = 'task-drawer-width'
const DRAWER_MIN = 420

export function clampDrawerWidth(w: number): number {
  return Math.min(Math.max(Math.round(w), DRAWER_MIN), window.innerWidth - 80)
}

function TaskDrawer({ code }: { code: string }) {
  const [width, setWidth] = useState(() => {
    try {
      const w = Number(localStorage.getItem(DRAWER_W_KEY))
      return w >= DRAWER_MIN ? w : 0 // 0 — дефолтная ширина из CSS
    } catch { return 0 }
  })
  // растягивание side-page (запрос владельца 10.11.2026): тянуть за левый
  // край, двойной клик — сброс; ширина переживает перезагрузку (localStorage,
  // паттерн Eve). Handle внутри drawer — с dnd доски не пересекается
  const onResizeDown = (e: RPointerEvent<HTMLDivElement>) => {
    e.preventDefault()
    const startX = e.clientX
    const startW = width || clampDrawerWidth(Math.min(760, window.innerWidth * 0.92))
    const move = (ev: PointerEvent) => setWidth(clampDrawerWidth(startW + (startX - ev.clientX)))
    const up = (ev: PointerEvent) => {
      const w = clampDrawerWidth(startW + (startX - ev.clientX))
      setWidth(w)
      try { localStorage.setItem(DRAWER_W_KEY, String(w)) } catch { /* приватный режим */ }
      window.removeEventListener('pointermove', move)
      window.removeEventListener('pointerup', up)
    }
    window.addEventListener('pointermove', move)
    window.addEventListener('pointerup', up)
  }
  return (
    <>
      <div className="scrim show" onClick={() => { window.location.hash = '#board' }} />
      <aside className="drawer show" aria-label="Карточка задачи"
        style={width ? { ['--drawer-w' as string]: `${width}px` } : undefined}>
        <div className="drawer-resize" onPointerDown={onResizeDown}
          onDoubleClick={() => { setWidth(0); try { localStorage.removeItem(DRAWER_W_KEY) } catch { /* noop */ } }}
          title="Потяните — измените ширину · двойной клик — сброс" />
        <div className="drawer-head">
          <span className="crumb">Проект · <b>{code}</b></span>
          <span className="sp" />
          <button className="btn small" onClick={() => { window.location.hash = `#${code}/page` }}>Полная страница</button>
          <button className="icon-btn" aria-label="Закрыть" onClick={() => { window.location.hash = '#board' }}><span><XIcon /></span></button>
        </div>
        <div className="drawer-body"><TaskBody code={code} /></div>
      </aside>
    </>
  )
}

function TaskFullPage({ code }: { code: string }) {
  return (
    <section className="taskpage" aria-label="Полная страница задачи">
      <div className="tp-head">
        <span className="crumb"><b>{code}</b> · полная страница</span>
        <button className="btn small" onClick={() => { window.location.hash = `#${code}` }}>← К доске</button>
      </div>
      <div className="tp-body"><div className="tp-inner"><TaskBody code={code} page /></div></div>
    </section>
  )
}

function TaskBody({ code, page }: { code: string; page?: boolean }) {
  const [card, setCard] = useState<TaskCard | null>(null)
  const [chronicle, setChronicle] = useState<ChronicleItem[]>([])
  const [liveRun, setLiveRun] = useState<LiveRun | null>(null)
  const [lastLog, setLastLog] = useState('')
  const [liveChecklists, setLiveChecklists] = useState<Record<string, ChecklistLine[]>>({})

  // подпись статуса: точная — из flow-версии задачи (gate.labels),
  // фолбэк — канонический словарь; кастомные статусы владельца не показываются ключами
  const L = (key: string): string =>
    (card as { gate?: { labels?: Record<string, string> } } | null)?.gate?.labels?.[key]
      ?? S_LABEL[key] ?? key
  const reload = () => {
    void api.task(code).then((c) => { setCard(c) })
      .catch(() => toast(`Задача ${code} не найдена`, 'bad'))
    void api.chronicle(code).then((r) => setChronicle(r.items))
      .catch(() => { /* хроника не критична: тихий фолбэк */ })
  }
  useEffect(reload, [code])

  // живой поток карточки (решение владельца 27.10.2026): активный прогон, токены,
  // строки лога и новые записи хроники появляются в реальном времени
  useEffect(() => {
    const es = new EventSource(`/api/v1/tasks/${code}/live`)
    es.addEventListener('run', (e) => {
      try {
        const d = JSON.parse((e as MessageEvent).data) as { agent?: string; minutes?: number; total?: number; stale?: boolean }
        setLiveRun(d.agent ? { agent: d.agent, minutes: d.minutes ?? 0, total: d.total ?? 0, stale: Boolean(d.stale) } : null)
        if (d.agent) reload()
      } catch { /* пустое событие — прогон завершён */ }
    })
    es.addEventListener('log', (e) => {
      try {
        const d = JSON.parse((e as MessageEvent).data) as { kind: string; text: string | null }
        if (d.text && d.kind !== 'prompt') setLastLog((d.text ?? '').slice(0, 140))
        // вопрос агента / согласие / проверка — карточка должна обновиться сразу
        if (['question', 'answer', 'policy', 'check'].includes(d.kind)) reload()
      } catch { /* ignore */ }
    })
    es.addEventListener('checklists', (e) => {
      try {
        const raw = JSON.parse((e as MessageEvent).data) as Record<
          string,
          { kind: string; text: string; status: string; level?: number; reason?: string | null }[]
        >
        const next: Record<string, ChecklistLine[]> = {}
        for (const [k, arr] of Object.entries(raw || {})) {
          next[k] = (arr ?? []).map((i) =>
            i.kind === 'heading'
              ? { kind: 'heading', level: i.level ?? 1, text: i.text }
              : { kind: 'item', text: i.text, status: i.status as ChecklistLine['status'], reason: i.reason ?? undefined })
        }
        setLiveChecklists(next)
      } catch { /* ignore */ }
    })
    es.addEventListener('chronicle', (e) => {
      try {
        const item = JSON.parse((e as MessageEvent).data) as ChronicleItem
        setChronicle((cur) => cur.some((x) => x.id === item.id) ? cur : [{ ...item, live: true }, ...cur])
      } catch { /* ignore */ }
    })
    es.onerror = () => { /* браузер переподключится сам */ }
    return () => es.close()
    // reload пересоздаётся каждым рендером — SSE-поток живёт по code
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [code])

  if (!card) return <div className="empty"><b>Загрузка…</b></div>

  const typeVisible = {
    developer: ['common_task', 'bug'].includes(card.type),
    reviewer: ['common_task', 'analyse_task'].includes(card.type),
    tester: ['common_task', 'qa_task', 'bug', 'story'].includes(card.type),
  }

  // Jira-раскладка полной страницы (запрос владельца 10.11.2026): основное
  // содержимое — левой колонкой, метаданные (переходы, эталон, связи) —
  // правым sticky-сайдбаром; drawer — одной колонкой как раньше
  const flow = (
    <>
      <DescBlock code={code} card={card} reload={reload} />
      {/* вложения — часть постановки (СТ FNR-22 5.5): в карточке с вкладками — на «Постановке» */}
      <AttachmentsBlock code={code} />
      <ChecksBlock code={code} checks={card.checks ?? []} claims={card.claims ?? []}
        unknowns={card.unknowns ?? []} reload={reload} />
      {typeVisible.developer && (
        <ChecklistBlock code={code} kind="developer" title="Smart чек-лист разработчика"
          liveItems={liveChecklists.developer} isRunning={Boolean(liveRun)} />
      )}
      {typeVisible.reviewer && (
        <ChecklistBlock code={code} kind="reviewer" title="Чек-лист ревьюера"
          liveItems={liveChecklists.reviewer} isRunning={Boolean(liveRun)} />
      )}
      {typeVisible.tester && (
        <ChecklistBlock code={code} kind="tester" title="Чек-лист тестировщика"
          liveItems={liveChecklists.tester} isRunning={Boolean(liveRun)} />
      )}
      {card.type === 'story' && <PsiBlock code={code} reload={reload} psiPath={card.psiPath ?? null} />}
      {typeVisible.reviewer && <ArtifactBlock code={code} kind="review_report" title="Отчёт о ревью" />}
      {typeVisible.tester && card.type !== 'story' && <ArtifactBlock code={code} kind="qa_report" title="Отчёт о тестировании" />}
      {/* Передача работы (СТ FNR_17 §5.3.1): handoff-документы прогона; без условий
        по типу задачи — артефакт прогона, а не этапа, видимость решают данные */}
      <HandoffBlock code={code} liveRun={liveRun} />
      <CommentsBlock code={code} />
      <ChronicleBlock code={code} chronicle={chronicle} liveRun={liveRun} lastLog={lastLog} />
    </>
  )
  const refLine = (
    /* ФТ-FNR14-07: версия и хэш эталона — всегда видно, на чём основан план */
    <div className="muted" style={{ fontSize: 11, margin: '-4px 0 8px' }}>
      Эталон постановки: v{card.refVersion ?? 1}
      {card.refHash ? <> · hash <span className="mono">{card.refHash.slice(0, 12)}</span></> : null}
    </div>
  )
  return (
    <>
      <TaskHead code={code} card={card} liveRun={liveRun} reload={reload} />

      {/* панель модерации «Одобрить/Отклонить» удалена (замечание владельца
        03.11.2026): рудимент старой реализации — «Одобрить» вела в статус
        backlog, которого в актуальных flow нет; переходы по статусам —
        кнопки TransBlock из gate.allowed ниже */}
      <WaitingBlock code={code} card={card} L={L} reload={reload} onManual={() => openForce(code)} />
      <QuestionsBlock code={code} questions={card.questions ?? []}
        allowedCommands={card.allowedCommands ?? []} reload={reload} />

      {page ? (
        <div className="tp-grid">
          <div className="tp-main">{flow}</div>
          <div className="tp-side">
            <TransBlock code={code} card={card} L={L} reload={reload} />
            {refLine}
            <RelationsBlock code={code} relations={card.relations ?? []} reload={reload} />
          </div>
        </div>
      ) : (
        <>
          <TransBlock code={code} card={card} L={L} reload={reload} />
          {refLine}
          <RelationsBlock code={code} relations={card.relations ?? []} reload={reload} />
          {flow}
        </>
      )}
    </>
  )
}
