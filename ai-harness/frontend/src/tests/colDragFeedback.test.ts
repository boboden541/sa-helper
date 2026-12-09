// AH-228: чистые хелперы визуальной обратной связи DnD колонок — «болтание»
// (наклон оверлея от горизонтальной скорости курсора) и делиметр места вставки
// (визуализация существующей семантики insert-before reorderColumns).
// Без React — по образцу tests/boardModel.test.ts.

import { describe, expect, it } from 'vitest'
import {
  TILT_MAX_DEG, decayVelocity, delimiterEdge, smoothVelocity, tiltDir,
  tiltOfVelocity, velocityOf,
} from '../features/board/colDragFeedback'
import { reorderColumns, type Column } from '../features/board/boardModel'

const cols = (ids: string[]): Column[] =>
  ids.map((id, i) => ({ id, label: id, color: '#000000', position: i + 1 }))

describe('velocityOf: instant pointer velocity px/ms', () => {
  it('dx/dt; direction is the sign', () => {
    expect(velocityOf(30, 100)).toBeCloseTo(0.3)
    expect(velocityOf(-30, 100)).toBeCloseTo(-0.3)
  })

  it('bad dt or non-finite dx gives 0 (two moves in one ms must not divide by zero)', () => {
    expect(velocityOf(30, 0)).toBe(0)
    expect(velocityOf(30, -5)).toBe(0)
    expect(velocityOf(Number.NaN, 100)).toBe(0)
    expect(velocityOf(30, Number.NaN)).toBe(0)
  })
})

describe('smoothVelocity: EMA — the overlay catches up instead of jumping', () => {
  it('blends prev toward the instant sample', () => {
    expect(smoothVelocity(0, 1, 0.5)).toBeCloseTo(0.5)
    expect(smoothVelocity(1, 0, 0.5)).toBeCloseTo(0.5)
    expect(smoothVelocity(0.3, 0.7, 0.35)).toBeCloseTo(0.3 + (0.7 - 0.3) * 0.35)
  })

  it('factor 0 keeps prev, factor 1 takes the instant', () => {
    expect(smoothVelocity(0.4, 9, 0)).toBeCloseTo(0.4)
    expect(smoothVelocity(0.4, 9, 1)).toBeCloseTo(9)
  })
})

describe('decayVelocity: velocity melts to zero on frames without movement', () => {
  it('decays toward zero keeping the sign', () => {
    expect(decayVelocity(2, 0.9)).toBeCloseTo(1.8)
    expect(decayVelocity(-2, 0.9)).toBeCloseTo(-1.8)
  })

  it('snaps to 0 under the threshold (horizontal at rest)', () => {
    expect(decayVelocity(0.008, 0.9)).toBe(0)
    expect(decayVelocity(-0.008, 0.9)).toBe(0)
    expect(decayVelocity(0, 0.9)).toBe(0)
  })
})

describe('tiltOfVelocity: velocity to degrees, tanh-limited ±TILT_MAX_DEG', () => {
  it('rest is horizontal', () => {
    expect(tiltOfVelocity(0)).toBe(0)
  })

  it('sign follows direction: rightward — clockwise (+), leftward — (−)', () => {
    expect(tiltOfVelocity(0.5)).toBeGreaterThan(0)
    expect(tiltOfVelocity(-0.5)).toBeLessThan(0)
    expect(tiltOfVelocity(-0.5)).toBeCloseTo(-tiltOfVelocity(0.5), 6)
  })

  it('monotonic while accelerating, then saturated exactly at the limit', () => {
    // разгон: чем быстрее, тем сильнее наклон (в пределах 0.1°..max; после
    // округления до 0.1° кривая упирается в предел уже при ~2 px/ms)
    const xs = [0.05, 0.1, 0.2, 0.4, 0.8, 1.2]
    let prev = 0
    for (const x of xs) {
      const t = tiltOfVelocity(x)
      expect(t).toBeGreaterThan(prev)
      expect(Math.abs(t)).toBeLessThanOrEqual(TILT_MAX_DEG)
      prev = t
    }
    // насыщение: tanh быстро упирается в предел и после округления стоит в нём
    for (const x of [3, 5, 50, 1000]) {
      expect(tiltOfVelocity(x)).toBe(TILT_MAX_DEG)
      expect(tiltOfVelocity(-x)).toBe(-TILT_MAX_DEG)
    }
  })

  it('rounds to 0.1° (stable CSS value) and tiny velocity is horizontal', () => {
    expect(tiltOfVelocity(50)).toBeCloseTo(Math.round(TILT_MAX_DEG * 10) / 10, 6)
    expect(tiltOfVelocity(0.0001)).toBe(0)
    expect(tiltOfVelocity(Number.NaN)).toBe(0)
  })
})

describe('tiltDir: direction marker for e2e (data-tilt)', () => {
  it('right/left/none', () => {
    expect(tiltDir(0)).toBe('none')
    expect(tiltDir(2.5)).toBe('right')
    expect(tiltDir(-2.5)).toBe('left')
  })
})

// AH-228: делиметр визуализирует СУЩЕСТВУЮЩУЮ семантику drop без её изменения.
// Наблюдённый факт о reorderColumns: захваченная колонка встаёт НА СЛОТ цели —
// сплайс ставит её по индексу цели в укороченном списке, поэтому тянем вправо —
// встаёт ПОСЛЕ цели (a→c даёт [b,c,a]), влево — ПЕРЕД ней (c→a даёт [c,a,b]).
// Инвариант владельца «после drop колонка оказывается ровно там, где показывал
// делиметр» выполняется, только если делиметр — грань будущего слота: влево —
// левая грань цели, вправо — правая. («Всегда левая грань» нарушила бы
// инвариант при драге вправо: колонка встала бы справа от показанного места.)
describe('delimiterEdge: the boundary of the slot the column will land in', () => {
  const shown = cols(['a', 'b', 'c', 'd'])

  it('forward drag (rightward): the target right edge — the column lands after it', () => {
    expect(delimiterEdge(shown, 'a', 'c')).toEqual({ colId: 'c', side: 'right' })
    expect(delimiterEdge(shown, 'b', 'd')).toEqual({ colId: 'd', side: 'right' })
    // и на соседнюю: a→b — та же картинка «встанет на её место»
    expect(delimiterEdge(shown, 'a', 'b')).toEqual({ colId: 'b', side: 'right' })
  })

  it('backward drag (leftward): the target left edge — the column lands before it', () => {
    expect(delimiterEdge(shown, 'c', 'a')).toEqual({ colId: 'a', side: 'left' })
    expect(delimiterEdge(shown, 'd', 'b')).toEqual({ colId: 'b', side: 'left' })
    expect(delimiterEdge(shown, 'b', 'a')).toEqual({ colId: 'a', side: 'left' })
  })

  it('none over the captured column, outside the board and without a target', () => {
    expect(delimiterEdge(shown, 'a', 'a')).toBeNull()
    expect(delimiterEdge(shown, 'a', null)).toBeNull()
    expect(delimiterEdge(shown, 'a', 'zzz')).toBeNull()
    expect(delimiterEdge(shown, 'zzz', 'a')).toBeNull()
  })

  it('INVARIANT: wherever the delimiter shows, the drop lands exactly there', () => {
    const ids = ['a', 'b', 'c', 'd']
    for (const from of ids) {
      for (const to of ids) {
        const delim = delimiterEdge(shown, from, to)
        const result = reorderColumns(shown, from, to)
        if (delim === null) {
          // делиметра нет — drop здесь невозможен (reorderColumns вернёт null)
          expect(result, `no delimiter from ${from} over ${to} — no drop either`).toBeNull()
          continue
        }
        expect(result, `delimiter on ${to} means a drop of ${from} works`).not.toBeNull()
        const toIdx = ids.indexOf(to)
        // захваченная встаёт ровно на слот цели — на место делиметра
        expect(result!.columns.map((c) => c.id)[toIdx], `${from} lands in ${to}'s slot`).toBe(from)
        // делиметр — грань цели со стороны движения (левая грань нового слота)
        expect(delim.colId).toBe(to)
        expect(delim.side).toBe(ids.indexOf(from) < toIdx ? 'right' : 'left')
      }
    }
  })
})
