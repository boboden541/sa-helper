// Vitest: свёрнутая колонка «Отменено» и side-page отменённых (AH-191, T5).
// Board рендерится с фикстурным реестром статусов и колонок (vi.mock —
// паттерн questions.test.tsx / runlog.test.tsx): отмена решается реестром
// («тип|canceled» → aliasColumnId), а не словарём. Интерактив —
// fireEvent (паттерн collapse.test.tsx).

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import type { TaskCard } from '../api/client'
import { Board } from '../features/board/Board'

const { cols, idx, types } = vi.hoisted(() => {
  const meta = (key: string, label: string, terminal: boolean, col: string) => ({
    key, label, terminal, closed: terminal, blocking: false, entry: !terminal,
    kind: null, position: 1, aliasColumnId: col,
  })
  const types = [
    {
      type: 'common_task', typeLabel: 'Задачи', statuses: [
        meta('todo', 'К работе', false, 'col-todo'),
        meta('in_progress', 'В работе', false, 'col-progress'),
        meta('canceled', 'Отменено', true, 'col-cancel'),
      ],
    },
    {
      type: 'story', typeLabel: 'Истории', statuses: [
        meta('todo', 'К работе', false, 'col-todo'),
        meta('canceled', 'Отменено', true, 'col-cancel'),
      ],
    },
  ]
  const idx: Record<string, typeof types[number]['statuses'][number]> = {}
  for (const t of types) for (const s of t.statuses) idx[`${t.type}|${s.key}`] = s
  const cols = [
    { id: 'col-todo', label: 'К работе', color: '#1f8fb5', position: 1 },
    { id: 'col-progress', label: 'В работе', color: '#3d63d2', position: 2 },
    { id: 'col-cancel', label: 'Отменено', color: '#8792a3', position: 3 },
  ]
  return { cols, idx, types }
})

// Board ходит в api (колонки) и в live-слой (EventSource в jsdom нет) — подменяем
vi.mock('../api/client', () => ({
  api: { aliasColumns: async () => cols },
}))
// useSyncExternalStore сверяет снапшот по ссылке — новый объект на каждый вызов
// даёт бесконечный перерендер, поэтому live-карта — стабильная ссылка
vi.mock('../shared/live', () => {
  const empty: Record<string, never> = {}
  return {
    subscribeLive: () => () => {},
    currentLive: () => empty,
    fmtTokens: (n: number) => String(n),
  }
})
vi.mock('../shared/statusRegistry', () => ({
  useStatusIndex: () => ({ types, idx }),
  useStatuses: () => types,
  statusId: (type: string, statusKey: string) => `${type}|${statusKey}`,
  reloadStatuses: async () => {},
}))

const canceled: TaskCard[] = [
  { code: 'AH-101', title: 'Отменённая один', priority: 'low', type: 'common_task', statusKey: 'canceled' },
  { code: 'AH-102', title: 'Отменённая два', priority: 'medium', type: 'story', statusKey: 'canceled' },
]
const active: TaskCard[] = [
  { code: 'AH-200', title: 'Активная', priority: 'high', type: 'common_task', statusKey: 'todo' },
]

function renderBoard(props: { boardEdit?: boolean; canceled?: TaskCard[] } = {}) {
  render(<Board tasks={active} reload={() => {}} boardEdit={props.boardEdit ?? false}
    typeFilters={[]} canceled={props.canceled ?? canceled} />)
}

beforeEach(() => {
  cleanup()
  window.location.hash = ''
})

describe('collapsed column «Отменено» (view mode)', () => {
  it('test_ac_t5_1_last_in_head_row: колонка последняя в строке заголовков, data-col из реестра, цвет колонки', async () => {
    renderBoard()
    await screen.findByText('К работе')
    const collapsed = document.querySelector('.col-collapsed') as HTMLElement | null
    expect(collapsed).toBeTruthy()
    expect(collapsed!.getAttribute('data-col')).toBe('col-cancel')
    expect(collapsed!.textContent).toContain('Отменено')
    expect(collapsed!.style.getPropertyValue('--st')).toBe('#8792a3')
    // после свёрнутой в строке заголовков ничего нет, перед ней — только .col-head
    const kids = [...(document.querySelector('.board-grid') as HTMLElement).children]
    const at = kids.findIndex((k) => k.classList.contains('col-collapsed'))
    expect(at).toBeGreaterThan(0)
    expect(kids.slice(0, at).every((k) => k.classList.contains('col-head'))).toBe(true)
  })

  it('test_ac_t5_2_counter: счётчик равен числу отменённых (не зависит от колонок и фильтра)', async () => {
    renderBoard()
    await screen.findByText('К работе')
    const collapsed = document.querySelector('.col-collapsed') as HTMLElement
    expect(collapsed.querySelector('.n')?.textContent).toBe('2')
  })

  it('сетка получает хвостовой трек 44px, ячейка-заглушка есть в полосе с ячейками', async () => {
    renderBoard()
    await screen.findByText('К работе')
    const grid = document.querySelector('.board-grid') as HTMLElement
    expect(grid.style.gridTemplateColumns).toContain('44px')
    // полоса «Без истории» — единственная полоса с ячейками (активная задача без истории)
    const stub = document.querySelector('.lane-cells .cell[data-col="col-cancel"]')
    expect(stub).toBeTruthy()
  })
})

describe('edit mode', () => {
  it('test_ac_t5_6_no_collapsed_in_edit: в «Правке доски» свёрнутой колонки нет, трека 44px нет', async () => {
    renderBoard({ boardEdit: true })
    await screen.findByDisplayValue('Отменено')
    expect(document.querySelector('.col-collapsed')).toBeNull()
    const grid = document.querySelector('.board-grid') as HTMLElement
    expect(grid.style.gridTemplateColumns).not.toContain('44px')
  })
})

describe('side-page «Отменённые задачи»', () => {
  it('test_ac_t5_3_drawer_over_board: клик открывает drawer.show поверх доски, в списке только canceled', async () => {
    renderBoard()
    await screen.findByText('К работе')
    fireEvent.click(document.querySelector('.col-collapsed') as HTMLElement)
    const drawer = document.querySelector('aside.drawer.show[aria-label="Отменённые задачи"]')
    expect(drawer).toBeTruthy()
    // доска не исчезает
    expect(document.querySelector('.board-grid')).toBeTruthy()
    const codes = [...drawer!.querySelectorAll('[data-code]')].map((el) => el.getAttribute('data-code'))
    expect(codes).toEqual(['AH-101', 'AH-102'])
    // crumb «Проект · Отменено · 2 задачи»
    expect(drawer!.textContent).toContain('Отменено')
    expect(drawer!.textContent).toContain('2 задачи')
  })

  it('test_ac_t5_4_close_without_reload: закрытие по scrim убирает drawer, доска остаётся', async () => {
    renderBoard()
    await screen.findByText('К работе')
    fireEvent.click(document.querySelector('.col-collapsed') as HTMLElement)
    expect(document.querySelector('aside.drawer.show')).toBeTruthy()
    fireEvent.click(document.querySelector('.scrim.show') as HTMLElement)
    expect(document.querySelector('aside.drawer.show')).toBeNull()
    expect(document.querySelector('.scrim.show')).toBeNull()
    expect(document.querySelector('.board-grid')).toBeTruthy()
  })

  it('закрытие по кнопке «Закрыть»', async () => {
    renderBoard()
    await screen.findByText('К работе')
    fireEvent.click(document.querySelector('.col-collapsed') as HTMLElement)
    fireEvent.click(screen.getByRole('button', { name: 'Закрыть' }))
    expect(document.querySelector('aside.drawer.show')).toBeNull()
  })

  it('test_ac_t5_5_code_click: клик по коду — hash #<code>, side-page закрыт до открытия карточки', async () => {
    renderBoard()
    await screen.findByText('К работе')
    fireEvent.click(document.querySelector('.col-collapsed') as HTMLElement)
    const code = [...document.querySelectorAll('aside.drawer.show [data-open-page]')]
      .find((el) => el.getAttribute('data-open-page') === 'AH-102') as HTMLElement
    fireEvent.click(code)
    expect(window.location.hash).toBe('#AH-102')
    // два drawer.show недопустимы — side-page убран до открытия карточки задачи
    expect(document.querySelector('aside.drawer.show[aria-label="Отменённые задачи"]')).toBeNull()
  })

  it('test_ac_t5_7_empty: без отменённых — счётчик «0» и пустое состояние в drawer-body', async () => {
    renderBoard({ canceled: [] })
    await screen.findByText('К работе')
    expect((document.querySelector('.col-collapsed .n') as HTMLElement).textContent).toBe('0')
    fireEvent.click(document.querySelector('.col-collapsed') as HTMLElement)
    const drawer = document.querySelector('aside.drawer.show[aria-label="Отменённые задачи"]') as HTMLElement
    expect(drawer).toBeTruthy()
    expect(drawer.textContent).toContain('Нет отменённых задач')
  })
})
