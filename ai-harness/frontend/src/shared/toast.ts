// Тосты как в макете (app.js toast + app.css .toasts/.toast).
// Данные структурированы вместо html-строк: код задачи приходит из API,
// и собирать его в innerHTML — XSS-дыра; рендерит App.tsx React-узлами.

export interface ToastAction { label: string; run: () => void }

export interface Toast {
  id: number
  kind: 'ok' | 'auto' | 'bad'
  text: string
  code?: string
  // AH-376: кнопка действия внутри тоста (например «Вернуть» после DnD);
  // клик — целиком на слое рендера (Toasts), данные модуль знать не должны
  action?: ToastAction
  // время жизни в мс; не задано — прежний дефолт 4200
  ttl?: number
}

const DEFAULT_TTL = 4200

let seq = 0
const items: Toast[] = []
const listeners = new Set<() => void>()

export function subscribeToasts(fn: () => void): () => void {
  listeners.add(fn)
  return () => { listeners.delete(fn) }
}

export function currentToasts(): Toast[] {
  return items
}

// снять тост раньше таймера: клик по кнопке действия, вытеснение новым
// уведомлением того же типа (AH-376)
export function closeToast(id: number): void {
  const i = items.findIndex((t) => t.id === id)
  if (i > -1) {
    items.splice(i, 1)
    listeners.forEach((l) => l())
  }
}

// code — код задачи, App выделяет его жирным перед текстом (как прежний <b>${code}</b>)
export function toast(
  msg: string | { code?: string; text: string; action?: ToastAction; ttl?: number },
  kind: Toast['kind'] = 'ok',
): Toast {
  const t: Toast = typeof msg === 'string'
    ? { id: ++seq, text: msg, kind, ttl: DEFAULT_TTL }
    : { id: ++seq, kind, ttl: DEFAULT_TTL, ...msg }
  items.push(t)
  listeners.forEach((l) => l())
  setTimeout(() => closeToast(t.id), t.ttl)
  return t
}
