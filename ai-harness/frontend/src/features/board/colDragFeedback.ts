// AH-228: чистые хелперы визуальной обратной связи DnD колонок в «Правке
// доски» — «болтание» захваченного заголовка (наклон оверлея от горизонтальной
// скорости курсора, владелец 09.12.2026: «ощущение физического веса») и
// делиметр места вставки. Без React — потребитель Board.tsx (CSS-переменная
// --tilt и data-tilt на оверлее, класс .delim на цели), тесты —
// tests/colDragFeedback.ts.

import type { Column } from './boardModel'

// «слегка болтается»: предел наклона в градусах
export const TILT_MAX_DEG = 6
// px/ms: скорость, дающая ~76% предела (перегиб tanh) — нормальная скорость мыши
export const TILT_VX_SCALE = 0.5
// всё, что меньше 0.1° после округления, — горизонталь (стабильный CSS-рендер)
export const TILT_EPS_DEG = 0.1
// доля скорости, тающая за кадр rAF без новых pointermove (~45 кадров от предела
// до нуля — плавная остановка «зависает в горизонталь», а не обрубается)
export const VELOCITY_DECAY = 0.9

// мгновенная горизонтальная скорость курсора, px/ms. Шумовые входы (два события
// в один и тот же timestamp, не-числа) — 0: делить на ноль нельзя.
export function velocityOf(dxPx: number, dtMs: number): number {
  if (!Number.isFinite(dxPx) || !Number.isFinite(dtMs) || dtMs <= 0) return 0
  return dxPx / dtMs
}

// сглаживание скорости (EMA): оверлей «догоняет» движение, а не прыгает по
// событиям мыши — tilt ведёт себя как вес, а не как дребезг.
export function smoothVelocity(prev: number, instant: number, factor = 0.35): number {
  return prev + (instant - prev) * factor
}

// кадр без новых pointermove: скорость тает к нулю (и наклон с ней) —
// «возвращаясь в горизонталь при остановке». Порог 0.01 px/ms — снап в точный 0.
export function decayVelocity(vx: number, factor = VELOCITY_DECAY): number {
  const next = vx * factor
  return Math.abs(next) < 0.01 ? 0 : next
}

// наклон в градусах: tanh даёт плавный предел ±TILT_MAX_DEG без жёсткого клампа;
// движение вправо — плюс (по часовой), влево — минус. Округление до 0.1°.
export function tiltOfVelocity(vxPxPerMs: number): number {
  if (!Number.isFinite(vxPxPerMs)) return 0
  const deg = TILT_MAX_DEG * Math.tanh(vxPxPerMs / TILT_VX_SCALE)
  const rounded = Math.round(deg * 10) / 10
  return Math.abs(rounded) < TILT_EPS_DEG ? 0 : rounded
}

// направление наклона — маркер для e2e (AC-3 проверяется по атрибуту, не пиксельно)
export type TiltDir = 'left' | 'right' | 'none'

export function tiltDir(tiltDeg: number): TiltDir {
  if (tiltDeg > 0) return 'right'
  if (tiltDeg < 0) return 'left'
  return 'none'
}

export interface DelimiterEdge { colId: string; side: 'left' | 'right' }

// Делиметр места вставки (AH-228) — визуализация СУЩЕСТВУЮЩЕЙ семантики drop
// без её изменения. Наблюдённый факт о reorderColumns (boardModel.ts:85):
// order.splice(toIdx, 0, …) зовётся на УЖЕ укоротившемся списке, поэтому
// захваченная колонка встаёт НА СЛОТ цели — тянем вправо: ПОСЛЕ цели
// (a→c даёт [b,c,a,d]), влево: ПЕРЕД ней (c→a даёт [c,a,b,d]).
// Отсюда сторона делиметра — грань будущего слота: влево — левая грань цели,
// вправо — правая. Только так выполняется инвариант владельца «после drop
// колонка оказывается ровно там, где показывал делиметр» (юнит-тест
// delimiterEdge › INVARIANT в tests/colDragFeedback.test.ts). Над захваченной
// колонкой и вне доски делиметра нет: там drop не работает (null).
export function delimiterEdge(
  shown: Column[], activeColId: string, overColId: string | null,
): DelimiterEdge | null {
  if (!overColId || overColId === activeColId) return null
  const fromIdx = shown.findIndex((c) => c.id === activeColId)
  const toIdx = shown.findIndex((c) => c.id === overColId)
  if (fromIdx < 0 || toIdx < 0) return null
  return { colId: overColId, side: fromIdx < toIdx ? 'right' : 'left' }
}
