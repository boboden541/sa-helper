// Vitest: блок «Проверки» — визуальная сверка и дизайн-ревью (СТ FNR-22 5.2).
// Строки visual/design_review со статусом словами и причиной неизвестности;
// галерея по сценариям с переключателем «эталон / сервис / разница», таблица
// расхождений стилей и отсутствующие элементы; перечень отличий дизайн-ревью.

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { type TaskCheck } from '../api/client'
import { ChecksBlock } from '../features/task-card/parts/ChecksBlock'

const R = '.harness/reports/AH-7/vis/r1/png'
const img = (id: string, theme = 'light', width = 1440) => ({
  ref: `${R}/${id}__${theme}-${width}-ref.png`,
  svc: `${R}/${id}__${theme}-${width}-svc.png`,
  diff: `${R}/${id}__${theme}-${width}-diff.png`,
})

const base = { batchId: 'b1', origin: 'daemon', claims: [], durationMs: 41000, createdAt: '2026-12-27T10:00:00Z' }

const visual: TaskCheck = {
  ...base, id: 'c-vis', check: 'vis', title: 'Сверка с прототипом', passed: false, unknowns: [],
  detail: 'РАСХОЖДЕНИЯ: 1/2 сценариев совпали с эталоном',
  artifacts: {
    kind: 'visual', state: 'done', pixelThreshold: 0.01, pixelApplied: true, total: 2, failed: 1,
    scenarios: [
      { id: 'board', theme: 'light', width: 1440, pass: true, pixelRatio: 0, pixelApplied: true, missing: [], mismatches: [], images: img('board') },
      {
        id: 'card-task', theme: 'light', width: 1440, pass: false, pixelRatio: 0.183, pixelApplied: true, classRatio: 0.46,
        missing: ['.tk-head'],
        mismatches: [{ element: '.tk-title', diffs: [{ prop: 'width', ref: '852px', svc: '220px' }] }],
        images: img('card-task'),
      },
    ],
  },
}
const visualUnknown: TaskCheck = {
  ...base, id: 'c-vis2', check: 'vis2', title: 'Сверка настроек', passed: false,
  unknowns: ['стенд не поднят или недоступен: http://127.0.0.1:21014'], detail: null,
  artifacts: { kind: 'visual', state: 'unknown' },
}
const review: TaskCheck = {
  ...base, id: 'c-dr', check: 'dr-vis', title: 'Дизайн-ревью: Сверка с прототипом', passed: false, unknowns: [],
  detail: 'Нарушений: 1, разрешено постановкой: 1',
  artifacts: {
    kind: 'design_review', state: 'done',
    differences: [
      { screen: 'card-task', place: 'шапка', reference: 'одна шапка', service: 'двойная шапка', verdict: 'violation' },
      { screen: 'board', place: 'шрифт', reference: 'Inter', service: 'системный', verdict: 'allowed', ref: 'РО-1' },
    ],
  },
}
const reviewOff: TaskCheck = {
  ...base, id: 'c-off', check: 'dr-off', title: 'Дизайн-ревью', passed: true, unknowns: [],
  detail: 'дизайн-ревью не подключено: агенту «Дизайн-ревьюер» не назначено подключение',
  artifacts: { kind: 'design_review', state: 'not_connected' },
}

// В node localStorage без файла нерабочий — in-memory подмена (паттерн collapse.test.tsx)
const store: Record<string, string> = {}
vi.stubGlobal('localStorage', {
  getItem: (k: string) => store[k] ?? null,
  setItem: (k: string, v: string) => { store[k] = v },
  removeItem: (k: string) => { delete store[k] },
})

beforeEach(() => {
  cleanup()
  for (const k of Object.keys(store)) delete store[k]
})

const renderBlock = (checks: TaskCheck[]) =>
  render(<ChecksBlock code="AH-7" checks={checks} claims={[]} unknowns={[]} reload={() => {}} />)

describe('ChecksBlock: визуальная сверка и дизайн-ревью (СТ FNR-22 5.2)', () => {
  it('статусы словами: провал, неизвестность с причиной, не подключено', () => {
    renderBlock([visual, visualUnknown, reviewOff])
    expect(screen.getByText('провал')).toBeTruthy()
    expect(screen.getByText('неизвестность')).toBeTruthy()
    expect(screen.getByText(/стенд не поднят или недоступен/)).toBeTruthy()
    expect(screen.getByText('не подключено')).toBeTruthy()
    expect(screen.getByText(/дизайн-ревью не подключено/)).toBeTruthy()
    // пометка «не подключено» не держит переход: бейдж считает только провал и неизвестность
    expect(screen.getByText('блокирует: 2')).toBeTruthy()
  })

  it('галерея открывается на первом сценарии с расхождениями: разница, таблица стилей, нет элементов', () => {
    renderBlock([visual])
    expect(screen.getByText(/2 сценариев, с расхождениями — 1/)).toBeTruthy()
    const tabs = screen.getAllByRole('tab')
    expect(tabs).toHaveLength(2)
    expect(tabs[1].getAttribute('aria-selected')).toBe('true')
    const pic = screen.getByRole('img') as HTMLImageElement
    expect(decodeURIComponent(pic.src)).toContain('card-task__light-1440-diff.png')
    expect(pic.src).toContain('/api/v1/tasks/AH-7/checks/c-vis/artifact?path=')
    expect(screen.getByText('Нет в сервисе: .tk-head')).toBeTruthy()
    const table = screen.getByRole('table')
    expect(within(table).getByText('852px')).toBeTruthy()
    expect(within(table).getByText('220px')).toBeTruthy()
    expect(screen.getByText(/классы эталона в сервисе 46.0%/)).toBeTruthy()
  })

  it('переключатель эталон / сервис / разница и выбор сценария', () => {
    renderBlock([visual])
    fireEvent.click(screen.getByRole('button', { name: 'Эталон' }))
    expect(decodeURIComponent((screen.getByRole('img') as HTMLImageElement).src)).toContain('card-task__light-1440-ref.png')
    fireEvent.click(screen.getByRole('button', { name: 'Сервис' }))
    expect(decodeURIComponent((screen.getByRole('img') as HTMLImageElement).src)).toContain('card-task__light-1440-svc.png')
    fireEvent.click(screen.getAllByRole('tab')[0])
    expect(decodeURIComponent((screen.getByRole('img') as HTMLImageElement).src)).toContain('board__light-1440-svc.png')
    expect(screen.queryByRole('table')).toBeNull()
  })

  it('дизайн-ревью: нарушение и разрешённое постановкой со ссылкой', () => {
    renderBlock([review])
    expect(screen.getByText('нарушение')).toBeTruthy()
    expect(screen.getByText('разрешено (РО-1)')).toBeTruthy()
    expect(screen.getByText(/сервис — двойная шапка/)).toBeTruthy()
  })
})
