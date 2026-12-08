// «Система ждёт человека» в реальном времени (решение владельца 08.12.2026):
// звук + системное уведомление браузера + мигание заголовка вкладки, когда
// появилась новая заявка (вопрос агента, согласие на команду, модерация) —
// без «проваливания» в задачу. Источник — GET /api/v1/notifications (тот же
// список, что в колоколе шапки); тики — live-слой (SSE, фолбэк-поллинг 5 с)
// и собственный интервал 10 с как страховка от «тихих» изменений.
// Ограничение браузеров: звук/уведомления работают, пока вкладка открыта.

import { subscribeLive } from './live'
import { toast } from './toast'

export interface ApprovalItem { id: string; code: string; message: string }

const MUTE_KEY = 'approvals.mute'
const TICK_MS = 10000
const MAX_ALERTS = 3 // за один тик озвучиваем не более трёх новых — шторм глушим

let items: ApprovalItem[] = []
const seen = new Set<string>()
let started = false
let inflight = false
let firstLoad = true
let stopFns: (() => void)[] = []
const listeners = new Set<(items: ApprovalItem[]) => void>()

let ctx: AudioContext | null = null
let titleTimer: ReturnType<typeof setInterval> | null = null
let baseTitle = ''

export function approvalsMuted(): boolean {
  try { return localStorage.getItem(MUTE_KEY) === '1' } catch { return false }
}

export function toggleApprovalsMute(): boolean {
  const next = !approvalsMuted()
  try { localStorage.setItem(MUTE_KEY, next ? '1' : '0') } catch { /* приватный режим */ }
  return next
}

// WebAudio звучит только после жеста пользователя: по первому клику
// разблокируем аудиоконтекст и один раз спрашиваем разрешение браузера
function unlock() {
  try {
    ctx ??= new AudioContext()
    if (ctx.state === 'suspended') void ctx.resume()
  } catch { /* звук не критичен */ }
  if ('Notification' in window && Notification.permission === 'default') {
    void Notification.requestPermission()
  }
}

function beep() {
  if (approvalsMuted() || !ctx) return
  try {
    if (ctx.state === 'suspended') void ctx.resume()
    const t0 = ctx.currentTime
    // двухтоновый «дзынь» 880 → 1174 Гц, затухание 0.35 с на тон
    for (const [freq, at] of [[880, 0], [1174.7, 0.18]] as const) {
      const o = ctx.createOscillator()
      const g = ctx.createGain()
      o.type = 'sine'
      o.frequency.value = freq
      g.gain.setValueAtTime(0.0001, t0 + at)
      g.gain.exponentialRampToValueAtTime(0.22, t0 + at + 0.02)
      g.gain.exponentialRampToValueAtTime(0.0001, t0 + at + 0.35)
      o.connect(g)
      g.connect(ctx.destination)
      o.start(t0 + at)
      o.stop(t0 + at + 0.4)
    }
  } catch { /* звук не критичен */ }
}

function browserNotification(n: ApprovalItem) {
  if (!('Notification' in window) || Notification.permission !== 'granted') return
  try {
    const not = new Notification(`AI-Harness: ждёт решения — ${n.code}`, {
      body: n.message.slice(0, 200),
      tag: n.id, // тот же вопрос не дублируется в центре уведомлений
    })
    not.onclick = () => {
      window.focus()
      window.location.hash = `#${n.code}` // App.applyHash откроет карточку
      not.close()
    }
  } catch { /* уведомления недоступны */ }
}

function flashTitle() {
  const n = items.length
  if (n > 0 && !titleTimer) {
    baseTitle = document.title
    let on = false
    titleTimer = setInterval(() => {
      on = !on
      document.title = on ? `🔔 (${n}) ждёт решения — AI-Harness` : baseTitle
    }, 1000)
  }
  if (n === 0 && titleTimer) {
    clearInterval(titleTimer)
    titleTimer = null
    document.title = baseTitle
  }
}

async function refresh() {
  if (inflight) return
  inflight = true
  try {
    const r = await fetch('/api/v1/notifications', { credentials: 'same-origin' })
    if (!r.ok) return
    const d = await r.json() as { items?: ApprovalItem[] }
    items = d.items ?? []
    const fresh = items.filter((n) => !seen.has(n.id))
    for (const n of items) seen.add(n.id)
    if (firstLoad) {
      firstLoad = false // бэклог на старте страницы не озвучиваем — только новые
    } else if (fresh.length > 0) {
      beep()
      for (const n of fresh.slice(0, MAX_ALERTS)) {
        toast({ code: n.code, text: n.message.slice(0, 140) }, 'auto')
        browserNotification(n)
      }
    }
    flashTitle()
    listeners.forEach((fn) => fn(items))
  } catch { /* сеть/401 — тихо, повторим на следующем тике */ } finally {
    inflight = false
  }
}

/** Принудительный опрос (например, сразу после ответа на вопрос в карточке). */
export function refreshApprovals(): void {
  void refresh()
}

export function subscribeApprovals(cb: (items: ApprovalItem[]) => void): () => void {
  listeners.add(cb)
  cb(items)
  if (!started) {
    started = true
    document.addEventListener('pointerdown', unlock, { once: true, capture: true })
    stopFns.push(subscribeLive(() => void refresh()))
    const timer = setInterval(() => void refresh(), TICK_MS)
    stopFns.push(() => clearInterval(timer))
    void refresh()
  }
  return () => {
    listeners.delete(cb)
    if (listeners.size === 0 && stopFns.length) {
      // последний слушатель ушёл (перезагрузка/StrictMode) — останавливаем всё
      stopFns.forEach((f) => f())
      stopFns = []
      started = false
      firstLoad = true // перезапуск снова молчит по бэклогу
      if (titleTimer) {
        clearInterval(titleTimer)
        titleTimer = null
        document.title = baseTitle
      }
    }
  }
}
