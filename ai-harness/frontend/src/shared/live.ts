// Живая активность агентов (решение владельца 27.10.2026): один SSE-поток
// /api/v1/activity/stream на всё приложение — доска, список, шапка карточки
// показывают «агент работает» и счётчик токенов (например «1300К»).
// Fallback: поллинг /api/v1/queue, если поток недоступен.
// AH-295: тот же поток приносит раздел projects — состояния проектов для строк
// боковой панели (пауза/остановка/путь) ≤2 с, второй SSE-связи не заводится;
// при мёртвом потоке состояния доносит опрос /pipeline-status в App (≤60 с).

export interface LiveTask {
  code: string
  title: string
  agent: string
  minutes: number
  stale: boolean
  input: number
  output: number
  cache: number
  total: number
}

import type { ProjectConveyorState } from '../api/client'

export type LiveProject = ProjectConveyorState

type Listener = () => void
const listeners = new Set<Listener>()
let snapshot: Record<string, LiveTask> = {}
let projectSnapshot: LiveProject[] = []

function apply(tasks: LiveTask[]) {
  const next: Record<string, LiveTask> = {}
  for (const t of tasks) next[t.code] = t
  snapshot = next
  listeners.forEach((fn) => fn())
}

function applyProjects(projects: LiveProject[]) {
  projectSnapshot = projects
  listeners.forEach((fn) => fn())
}

function startPolling() {
  listeners.forEach((fn) => fn())
  const tick = () => {
    void fetch('/api/v1/queue', { credentials: 'same-origin' })
      .then((r) => r.json())
      .then((d) => apply((d.working ?? []).map(
        (w: { code: string; agent: string; minutes?: number }) => ({
          code: w.code, title: '', agent: w.agent, minutes: w.minutes ?? 0,
          stale: false, input: 0, output: 0, cache: 0, total: 0,
        }))))
      .catch(() => {})
  }
  tick()
  return setInterval(tick, 5000)
}

let started = false
function start() {
  if (started) return
  started = true
  const connect = () => {
    const es = new EventSource('/api/v1/activity/stream')
    es.onopen = () => { listeners.forEach((fn) => fn()) }
    es.onmessage = (e) => {
      try {
        // AH-295: раздел projects аддитивен — сообщение без него (старый бэкенд)
        // не сбрасывает состояния проектов; потребители .tasks не затронуты
        const d = JSON.parse(e.data) as { tasks?: LiveTask[]; projects?: LiveProject[] }
        apply(d.tasks ?? [])
        if (Array.isArray(d.projects)) applyProjects(d.projects)
      } catch { /* keep-alive */ }
    }
    es.onerror = () => {
      es.close()
      if (!pollTimer) pollTimer = startPolling()
      // поток вернётся при следующем переподключении вкладки — пробуем раз в 30 с
      if (!retryTimer) retryTimer = setInterval(() => {
        if (document.visibilityState !== 'visible') return
        es.close()
        clearInterval(retryTimer!); retryTimer = null
        if (pollTimer) { clearInterval(pollTimer); pollTimer = null }
        connect()
      }, 30000)
    }
  }
  let pollTimer: ReturnType<typeof setInterval> | null = null
  let retryTimer: ReturnType<typeof setInterval> | null = null
  connect()
}

export function subscribeLive(fn: Listener): () => void {
  start()
  listeners.add(fn)
  return () => listeners.delete(fn)
}

export function currentLive(): Record<string, LiveTask> {
  return snapshot
}

/** Состояния проектов из последнего сообщения потока (строки боковой панели). */
export function currentLiveProjects(): LiveProject[] {
  return projectSnapshot
}

export function liveTask(code: string): LiveTask | null {
  return snapshot[code] ?? null
}

/** «1300К» (1 300 000 токенов) — формат владельца. */
export function fmtTokens(n: number | null | undefined): string {
  if (!n) return ''
  return n >= 1000 ? `${Math.round(n / 1000)}К` : String(n)
}
