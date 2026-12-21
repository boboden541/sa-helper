// Живые логи прогона агента (FNR-21 FR-8.2):
// SSE-поток с фолбэком на поллинг; Markdown-рендер мыслей и отчётов,
// сгруппированные карточки инструментов (Bash-терминал, Edit-diff, Read/Grep),
// фильтры по категориям, поиск и бейджи модели/контекста на чипах прогонов.

import { memo, useEffect, useMemo, useRef, useState } from 'react'
import { api } from '../../api/client'
import { fmtTokens } from '../../shared/live'
import { renderMarkdown } from '../../shared/markdown'
import { toast } from '../../shared/toast'
import {
  computeLineDiff,
  groupLogLines,
  stripAnsi,
  summarizeToolCall,
  toolLabel,
  type GroupedEntry,
  type LogCategory,
  type LogLine,
} from './runLogModel'

interface RunInfo {
  id: string
  attempt: number
  running: boolean
  stale: boolean
  outcome: string | null
  agent: string
  startedAt: string
  heartbeatAt: string | null
  finishedAt: string | null
  statusKey: string
  input: number
  output: number
  cache: number
  tokens: number
  lastContextTokens?: number
  modelUsed?: string
  connectionName?: string
  logPruned: boolean
  logRetentionDays: number
}

const KIND_LABEL: Record<string, string> = {
  prompt: 'промт', thinking: 'агент', tool: 'инструмент', tool_result: 'результат',
  system: 'система', report: 'отчёт',
  question: 'вопрос', answer: 'ответ', policy: 'политика', check: 'проверка',
  checklist: 'чеклист', create_tasks: 'подзадачи', resource: 'ресурс', stop: 'стоп',
}
const KIND_COLOR: Record<string, string> = {
  prompt: '#c07d1e', thinking: '#3d63d2', tool: '#7d4fd1',
  tool_result: '#8792a3', system: '#8792a3', report: '#25935b',
  question: '#c2601a', answer: '#25935b', policy: '#c0392b', check: '#7d4fd1',
  checklist: '#25935b', create_tasks: '#25935b', resource: '#1a73e8', stop: '#c0392b',
}

type FilterKey = 'all' | LogCategory

const FILTERS: [FilterKey, string][] = [
  ['all', 'Всё'],
  ['thought', 'Мысли и отчёты'],
  ['tool', 'Инструменты'],
  ['check', 'Проверки'],
  ['policy', 'Политика / Вопросы'],
]

// FNR-21 FR-8.1: полный вывод обрезанного инструмента подгружается по кнопке
function FullOutput({ runId, tuid, orig }: { runId: string | null; tuid: string; orig: number }) {
  const [text, setText] = useState<string | null>(null)
  const [failed, setFailed] = useState(false)
  if (!runId || !tuid) return null
  if (text !== null) return <pre className="rl-term-out rl-out-full">{text}</pre>
  return (
    <button
      type="button"
      className="rl-out-btn"
      onClick={() => {
        api.runOutput(runId, tuid).then((t) => setText(t)).catch(() => setFailed(true))
      }}
    >
      {failed ? 'Полный вывод недоступен' : `Показать полностью (~${Math.max(1, Math.round(orig / 1024))} КБ)`}
    </button>
  )
}

function TruncFooter({ result, runId }: { result?: LogLine; runId: string | null }) {
  const d = (result?.data ?? null) as Record<string, unknown> | null
  if (!d || d.truncated !== true) return null
  const tuid = typeof d.tool_use_id === 'string' ? d.tool_use_id : ''
  const orig = typeof d.original_chars === 'number' ? d.original_chars : 0
  return <FullOutput runId={runId} tuid={tuid} orig={orig} />
}

function ToolBody({ name, input, result, runId }: {
  name: string
  input?: Record<string, unknown>
  result?: LogLine
  runId: string | null
}) {
  const outText = result?.text ? stripAnsi(result.text) : ''
  if (name === 'Bash') {
    const cmd = String(input?.command ?? '')
    return (
      <div className="rl-tool-body">
        {cmd && <pre className="rl-term-cmd">$ {cmd}</pre>}
        {outText && <pre className="rl-term-out">{outText}</pre>}
        <TruncFooter result={result} runId={runId} />
      </div>
    )
  }
  if (name === 'Edit' && input && ('old_string' in input || 'new_string' in input)) {
    const diff = computeLineDiff(String(input.old_string ?? ''), String(input.new_string ?? ''))
    return (
      <div className="rl-tool-body">
        <div className="rl-diff">
          {diff.map((d, idx) => (
            <div key={idx} className={`rl-diff-line rl-diff-${d.kind}`}>
              <span className="rl-diff-sign">{d.kind === 'del' ? '-' : d.kind === 'add' ? '+' : ' '}</span>
              <span>{d.text}</span>
            </div>
          ))}
        </div>
        {outText && <pre className="rl-term-out">{outText}</pre>}
      </div>
    )
  }
  if (name === 'Write' && input?.content) {
    return (
      <div className="rl-tool-body">
        <pre className="rl-term-out">{String(input.content)}</pre>
        {outText && <div className="muted" style={{ fontSize: 11, marginTop: 4 }}>{outText}</div>}
      </div>
    )
  }
  const inpJson = input && Object.keys(input).length ? JSON.stringify(input, null, 2) : ''
  return (
    <div className="rl-tool-body">
      {inpJson && <pre className="rl-term-cmd">{inpJson}</pre>}
      {outText && <pre className="rl-term-out">{outText}</pre>}
      <TruncFooter result={result} runId={runId} />
    </div>
  )
}

const EntryRow = memo(function EntryRow({
  entry,
  defaultOpen,
  runId,
}: {
  entry: GroupedEntry
  defaultOpen: boolean
  runId: string | null
}) {
  const { line, result, isError } = entry
  const color = KIND_COLOR[line.kind] ?? '#8792a3'

  if (line.kind === 'prompt') {
    return (
      <details className="rl-card rl-card-meta">
        <summary className="rl-card-head" style={{ color }}>
          <span className="rl-badge" style={{ borderColor: color, color }}>промт</span>
          <span className="rl-summary">скилл и контекст задачи ({(line.text ?? '').length} симв.)</span>
        </summary>
        <div className="rl-md" dangerouslySetInnerHTML={{ __html: renderMarkdown(line.text ?? '') }} />
      </details>
    )
  }

  if (line.kind === 'tool') {
    const name = line.text ?? 'tool'
    const input = (line.data?.input && typeof line.data.input === 'object')
      ? (line.data.input as Record<string, unknown>)
      : undefined
    const summary = summarizeToolCall(name, input)
    const open = defaultOpen || isError
    return (
      <details className={`rl-card rl-card-tool ${isError ? 'rl-card-err' : ''}`} open={open || undefined}>
        <summary className="rl-card-head">
          <span className="rl-tool-pill">{toolLabel(name)}</span>
          {summary && <code className="rl-tool-sum">{summary}</code>}
          <span className="sp" />
          {result && (
            <span className={`rl-status ${isError ? 'err' : 'ok'}`}>
              {isError ? '✕ ошибка' : '✓'}
            </span>
          )}
        </summary>
        <ToolBody name={name} input={input} result={result} runId={runId} />
      </details>
    )
  }

  if (line.kind === 'thinking' || line.kind === 'report') {
    const isReport = line.kind === 'report'
    return (
      <div className={`rl-card ${isReport ? 'rl-card-report' : 'rl-card-thought'}`}>
        <div className="rl-card-meta-row">
          <span className="rl-badge" style={{ borderColor: color, color }}>
            {KIND_LABEL[line.kind]}
          </span>
          <span className="rl-time">{fmtTime(line.at)}</span>
        </div>
        <div
          className="rl-md"
          dangerouslySetInnerHTML={{ __html: renderMarkdown(line.text ?? '') }}
        />
      </div>
    )
  }

  if (line.kind === 'tool_result') {
    return (
      <details className={`rl-card rl-card-tool ${isError ? 'rl-card-err' : ''}`}>
        <summary className="rl-card-head">
          <span className="rl-badge" style={{ borderColor: color, color }}>результат</span>
          <span className="rl-summary">{stripAnsi(line.text ?? '').slice(0, 120)}</span>
        </summary>
        <pre className="rl-term-out">{stripAnsi(line.text ?? '')}</pre>
        <TruncFooter result={line} runId={runId} />
      </details>
    )
  }

  // system, policy, question, answer, check, create_tasks, resource, stop
  return (
    <div className={`rl-card rl-card-callout ${isError || line.kind === 'stop' ? 'rl-card-err' : ''}`}>
      <span className="rl-badge" style={{ borderColor: color, color }}>
        {KIND_LABEL[line.kind] ?? line.kind}
      </span>
      <span className="rl-callout-text">{line.text}</span>
      <span className="rl-time">{fmtTime(line.at)}</span>
    </div>
  )
})

export function RunLogPanel({ code }: { code: string }) {
  const [runs, setRuns] = useState<RunInfo[]>([])
  const [lines, setLines] = useState<LogLine[]>([])
  const [viewRun, setViewRun] = useState<string | null>(null)
  const [live, setLive] = useState(false)
  const [nudge, setNudge] = useState(0)
  const [filter, setFilter] = useState<FilterKey>('all')
  const [query, setQuery] = useState('')
  const [expandAll, setExpandAll] = useState(false)
  const boxRef = useRef<HTMLDivElement>(null)
  const pinBottom = useRef(true)

  const active = runs.find((r) => r.running) ?? null
  const viewed = runs.find((r) => r.id === viewRun) ?? null

  const reloadRuns = () => {
    void api.runs(code).then((r) => {
      setRuns(r)
      setViewRun((cur) => cur ?? r[0]?.id ?? null)
    }).catch(() => {})
  }
  useEffect(reloadRuns, [code])
  useEffect(() => {
    const t = setInterval(reloadRuns, 5000)
    return () => clearInterval(t)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [code])

  // активный прогон: SSE; ошибка/закрытие → поллинг раз в 2 с
  useEffect(() => {
    if (!active?.id) { setLive(false); return }
    setViewRun(active.id)
    setLines([])
    pinBottom.current = true
    requestAnimationFrame(() => boxRef.current?.scrollIntoView({ behavior: 'smooth', block: 'nearest' }))
    let last = 0
    let poll: ReturnType<typeof setInterval> | null = null
    const append = (items: LogLine[]) => {
      if (!items.length) return
      setLines((cur) => [...cur, ...items.filter((x) => x.seq > (cur[cur.length - 1]?.seq ?? 0))])
    }
    const startPolling = () => {
      if (poll) return
      setLive(false)
      poll = setInterval(() => {
        void api.runLog(active.id, last).then((r: { items: LogLine[]; last: number }) => {
          last = r.last
          append(r.items)
        }).catch(() => {})
      }, 2000)
    }
    const es = new EventSource(`/api/v1/tasks/${code}/run-log/stream`)
    es.onopen = () => setLive(true)
    es.onmessage = (e) => {
      try {
        const item = JSON.parse(e.data) as LogLine
        last = Math.max(last, item.seq)
        append([item])
      } catch { /* keep-alive */ }
    }
    es.onerror = () => { es.close(); startPolling() }
    return () => {
      es.close()
      if (poll) clearInterval(poll)
    }
  }, [active?.id, code, nudge])

  useEffect(() => {
    if (active?.id || !viewRun) return
    void api.runLog(viewRun, 0).then((r: { items: LogLine[] }) => setLines(r.items)).catch(() => {})
  }, [active?.id, viewRun])

  useEffect(() => {
    const box = boxRef.current
    if (box && pinBottom.current) box.scrollTop = box.scrollHeight
  }, [lines])

  const grouped = useMemo(() => groupLogLines(lines), [lines])

  const counts = useMemo(() => {
    const c: Record<FilterKey, number> = { all: grouped.length, thought: 0, tool: 0, check: 0, policy: 0, meta: 0 }
    for (const g of grouped) c[g.category] += 1
    return c
  }, [grouped])

  const visible = useMemo(() => {
    const q = query.trim().toLowerCase()
    return grouped.filter((g) => {
      if (filter !== 'all' && g.category !== filter) return false
      if (!q) return true
      const hay = [
        g.line.text ?? '',
        g.result?.text ?? '',
        g.line.data ? JSON.stringify(g.line.data) : '',
      ].join(' ').toLowerCase()
      return hay.includes(q)
    })
  }, [grouped, filter, query])

  const openHistory = (runId: string) => {
    setViewRun(runId)
    void api.runLog(runId, 0).then((r: { items: LogLine[] }) => setLines(r.items)).catch(() => {})
    requestAnimationFrame(() => boxRef.current?.scrollIntoView({ behavior: 'smooth', block: 'nearest' }))
  }

  const interrupt = () => {
    const reason = window.prompt('Причина перехвата (обязательно)')
    if (!reason?.trim()) return
    void api.interrupt(code, reason.trim())
      .then(() => toast('Прогон прерван: агент будет остановлен на тике демона', 'ok'))
      .catch((err: Error) => toast(err.message, 'bad'))
  }

  return (
    <div className="rl-panel">
      <div className="rl-runs">
        {runs.length === 0 && <div className="muted" style={{ fontSize: 12 }}>Прогонов ещё не было — задача ждёт своей очереди или исполняется человеком.</div>}
        {runs.map((r) => (
          <button key={r.id} className={`rl-run ${viewRun === r.id ? 'sel' : ''}`}
            onClick={() => { if (!r.running) openHistory(r.id); else setNudge((n) => n + 1) }}
            title={r.logPruned
              ? `Лог удалён хранением (${r.logRetentionDays} дн.) — итог прогона в хронике задачи`
              : r.running ? 'Показать живой лог этого прогона' : 'Показать лог прогона'}>
            <span className="num">#{r.attempt}</span>
            <span>{r.agent}</span>
            {r.modelUsed && (
              <span className="mini-chip mono" title={r.connectionName ? `подключение: ${r.connectionName}` : undefined}>
                {r.modelUsed}
              </span>
            )}
            {r.running
              ? <span className="mini-chip mc-accent">{r.stale ? 'пульс потерян' : `работает · пульс ${hbAgo(r.heartbeatAt)}`}</span>
              : <span className={`mini-chip ${r.outcome === 'success' ? 'mc-green' : 'mc-red'}`}>{r.outcome ?? '—'}</span>}
            {r.tokens
              ? <span className="mini-chip" title={`${r.input} вход + ${r.output} ответ + ${r.cache} кэш`}>{fmtTokens(r.tokens)}</span>
              : null}
            {r.lastContextTokens
              ? <span className="mini-chip" title="Заполненность контекста последнего хода">окно {fmtTokens(r.lastContextTokens)}</span>
              : null}
            <span className="muted" style={{ fontSize: 11 }}>{new Date(r.startedAt).toLocaleString('ru-RU', { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit' })}</span>
          </button>
        ))}
      </div>
      {active && (
        <div className="rl-live">
          <span className={`dot ${live ? 'pulse' : ''}`} style={{ background: live ? '#25935b' : '#c2601a' }} />
          {live ? 'живой поток' : 'поток недоступен — поллинг 2 с'}
          <span className="fill" />
          <button className="btn danger small" onClick={interrupt}>✕ Прервать</button>
        </div>
      )}
      {grouped.length > 0 && (
        <div className="rl-toolbar">
          <div className="rl-filters">
            {FILTERS.map(([k, label]) => (
              <button
                key={k}
                type="button"
                className={`rl-flt ${filter === k ? 'active' : ''}`}
                onClick={() => setFilter(k)}
              >
                {label} <span className="rl-flt-n">{counts[k]}</span>
              </button>
            ))}
          </div>
          <input
            className="rl-search"
            type="search"
            placeholder="Поиск по логу…"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
          />
          <button
            type="button"
            className="btn small"
            onClick={() => setExpandAll((v) => !v)}
          >
            {expandAll ? 'Свернуть инструменты' : 'Раскрыть инструменты'}
          </button>
        </div>
      )}
      <div className="rl-box" ref={boxRef}
        onScroll={(e) => {
          const el = e.currentTarget
          pinBottom.current = el.scrollHeight - el.scrollTop - el.clientHeight < 40
        }}>
        {lines.length === 0 && viewRun && (
          <div className="muted" style={{ fontSize: 12 }}>
            {viewed?.logPruned
              ? `Лог удалён хранением: сырые строки хранятся ${viewed.logRetentionDays} дн. Итог прогона — в хронике задачи.`
              : 'Лог пуст.'}
          </div>
        )}
        {lines.length > 0 && visible.length === 0 && (
          <div className="muted" style={{ fontSize: 12 }}>По фильтру ничего не найдено.</div>
        )}
        {visible.map((entry) => (
          <EntryRow key={`${entry.key}-${expandAll ? '1' : '0'}`} entry={entry} defaultOpen={expandAll} runId={viewRun} />
        ))}
      </div>
    </div>
  )
}

function hbAgo(hb: string | null): string {
  if (!hb) return '?'
  return `${Math.max(0, Math.round((Date.now() - new Date(hb).getTime()) / 1000))} с назад`
}

function fmtTime(iso: string): string {
  if (!iso) return ''
  const d = new Date(iso)
  return Number.isNaN(d.getTime()) ? '' : d.toLocaleTimeString('ru-RU', { hour: '2-digit', minute: '2-digit', second: '2-digit' })
}
