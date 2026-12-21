// Vitest: тост «Вернуть» после ручного DnD-перехода (AH-376, история AH-374).
// Жест dnd-kit в jsdom не эмулируется — переход воспроизводится прямым вызовом
// applyDrop: ровно тот же путь, что onDragEnd доски (Board.tsx). Тосты рисует
// продакшен-компонент Toasts — его же рендерит App, отдельной тестовой
// разметки нет. Реестр статусов и api — vi.mock (паттерн
// collapsedCanceled.test.tsx); fake timers — для ttl тоста.

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createElement } from 'react'
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { applyDrop, Board, type DropEnv } from '../features/board/Board'
import { Toasts } from '../shared/toasts'
import { undoLast } from '../shared/undo'
import { currentToasts } from '../shared/toast'
import type { TaskCard } from '../api/client'

const { apiMock, cols, idx, types } = vi.hoisted(() => {
  const meta = (key: string, label: string, terminal: boolean, col: string) => ({
    key, label, terminal, closed: terminal, blocking: false, entry: !terminal,
    kind: null, position: 1, aliasColumnId: col,
  })
  const types = [
    {
      type: 'common_task', typeLabel: 'Задачи', statuses: [
        meta('todo', 'К работе', false, 'col-todo'),
        meta('in_progress', 'В работе', false, 'col-progress'),
        meta('done', 'Готово', true, 'col-done'),
      ],
    },
  ]
  const idx: Record<string, typeof types[number]['statuses'][number]> = {}
  for (const t of types) for (const s of t.statuses) idx[`${t.type}|${s.key}`] = s
  const cols = [
    { id: 'col-todo', label: 'К работе', color: '#1f8fb5', position: 1 },
    { id: 'col-progress', label: 'В работе', color: '#3d63d2', position: 2 },
    { id: 'col-done', label: 'Готово', color: '#25935b', position: 3 },
  ]
  const apiMock = {
    aliasColumns: vi.fn(async () => cols),
    task: vi.fn(),
    transition: vi.fn(),
    revertTransition: vi.fn(),
  }
  return { apiMock, cols, idx, types }
})

vi.mock('../api/client', () => ({ api: apiMock }))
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

const card: TaskCard = {
  code: 'AH-500', title: 'Задача на перенос', priority: 'medium', type: 'common_task',
  statusKey: 'todo',
  gate: { allowed: ['in_progress', 'done'], denied: [] },
}

// среда applyDrop — то, что Board передаёт из onDragEnd; reload изолирован
// для проверки «после отката доска перечитывается»
function dropEnv(): DropEnv {
  return {
    colOf: (type, statusKey) => idx[`${type}|${statusKey}`]?.aliasColumnId ?? '',
    columnLabelOf: (cid) => cols.find((c) => c.id === cid)?.label ?? cid,
    isTerminalStatus: (type, statusKey) => Boolean(idx[`${type}|${statusKey}`]?.terminal),
    reload: vi.fn(),
  }
}

function toastText(): string {
  return currentToasts().map((t) => t.text).join('\n')
}

function renderToasts(): void {
  render(createElement(Toasts))
}

function renderBoard(tasks: TaskCard[]): ReturnType<typeof render> {
  return render(createElement(Board, {
    tasks, reload: () => {}, boardEdit: false, typeFilters: [], canceled: [],
  }))
}

beforeEach(async () => {
  cleanup()
  vi.useRealTimers()
  // тосты и undo-стек — глобальные модули: дренируем прошлое, чтобы тесты
  // не зависели от порядка. Порядок важен: undoLast исполняет revertDrop,
  // который создаёт тост «Возвращено», — срез тостов должен идти ПОСЛЕ
  // дрена стека. Срез length=0 вместо closeToast в цикле: splice по живому
  // массиву внутри for..of пропускает соседей
  await act(async () => {
    while (await undoLast() !== null) { /* стек undo доски */ }
    currentToasts().length = 0
  })
  vi.clearAllMocks()
  apiMock.aliasColumns.mockResolvedValue(cols)
  apiMock.task.mockResolvedValue(card)
  apiMock.transition.mockResolvedValue({ applied: true })
  apiMock.revertTransition.mockResolvedValue({ applied: true, status: 'todo' })
})

describe('undo-тост после DnD (AH-376)', () => {
  it('test_ac1_toast_appears_and_closes_by_5s_timer: тост «Задача переведена…» + кнопка «Вернуть», ttl 5 c (не 4200)', async () => {
    vi.useFakeTimers()
    renderToasts()
    await act(async () => { await applyDrop('AH-500', 'col-progress', 'В работе', dropEnv()) })
    expect(toastText()).toContain('Задача переведена в «В работе»')
    expect(screen.getByRole('button', { name: 'Вернуть' })).toBeTruthy()
    // 4900 мс — тост ещё жив (дефолт 4200 уже бы убил его)
    act(() => { vi.advanceTimersByTime(4900) })
    expect(screen.getByRole('button', { name: 'Вернуть' })).toBeTruthy()
    act(() => { vi.advanceTimersByTime(100) })
    expect(screen.queryByRole('button', { name: 'Вернуть' })).toBeNull()
    expect(document.querySelector('.toasts')!.children.length).toBe(0)
  })

  it('test_ac2_revert_click: клик «Вернуть» зовёт api.revertTransition и после успеха показывает «Возвращено…» + reload', async () => {
    const env = dropEnv()
    renderToasts()
    await act(async () => { await applyDrop('AH-500', 'col-progress', 'В работе', env) })
    fireEvent.click(screen.getByRole('button', { name: 'Вернуть' }))
    await screen.findByText('Возвращено в «К работе»')
    expect(apiMock.revertTransition).toHaveBeenCalledTimes(1)
    expect(apiMock.revertTransition).toHaveBeenCalledWith('AH-500')
    expect(env.reload).toHaveBeenCalled()
    // тост одноразовый: «переведена» закрыт кликом, остался только ответ
    expect(toastText()).not.toContain('Задача переведена')
  })

  it('revert отказ (applied=false) — bad-тост с reason из ответа, «Возвращено» нет', async () => {
    apiMock.revertTransition.mockResolvedValue(
      { applied: false, reason: 'Повторный откат запрещён (REVERT)' })
    renderToasts()
    await act(async () => { await applyDrop('AH-500', 'col-progress', 'В работе', dropEnv()) })
    fireEvent.click(screen.getByRole('button', { name: 'Вернуть' }))
    await screen.findByText('Откат не применён: Повторный откат запрещён (REVERT)')
    expect(toastText()).not.toContain('Возвращено')
  })

  it('revert сетевая ошибка — bad-тост с сообщением ошибки', async () => {
    apiMock.revertTransition.mockRejectedValue(new Error('сеть недоступна'))
    renderToasts()
    await act(async () => { await applyDrop('AH-500', 'col-progress', 'В работе', dropEnv()) })
    fireEvent.click(screen.getByRole('button', { name: 'Вернуть' }))
    await screen.findByText('Откат не применён: сеть недоступна')
  })

  it('test_ac4_ctrl_z_same_mechanism: Ctrl+Z (undoLast) — тот же revert-эндпоинт, тост закрыт, «Возвращено…» показано', async () => {
    const env = dropEnv()
    renderToasts()
    await act(async () => { await applyDrop('AH-500', 'col-progress', 'В работе', env) })
    await act(async () => { await undoLast() })
    expect(apiMock.revertTransition).toHaveBeenCalledTimes(1)
    expect(apiMock.revertTransition).toHaveBeenCalledWith('AH-500')
    expect(env.reload).toHaveBeenCalled()
    expect(toastText()).toContain('Возвращено в «К работе»')
    expect(toastText()).not.toContain('Задача переведена')
  })

  it('новый DnD заменяет прежний тост отката (один активный)', async () => {
    renderToasts()
    await act(async () => { await applyDrop('AH-500', 'col-progress', 'В работе', dropEnv()) })
    apiMock.task.mockResolvedValue(
      { ...card, code: 'AH-501', statusKey: 'todo', gate: { allowed: ['in_progress'], denied: [] } })
    await act(async () => { await applyDrop('AH-501', 'col-progress', 'В работе', dropEnv()) })
    expect(toastText()).not.toContain('AH-500')
    expect(toastText()).toContain('AH-501')
    expect(currentToasts().filter((t) => t.text.includes('Задача переведена')).length).toBe(1)
  })

  it('live-обновление статуса (агентский переход) тост не создаёт', async () => {
    const moved: TaskCard = { ...card, statusKey: 'in_progress' }
    const view = renderBoard([{ ...card }])
    renderToasts()
    await screen.findByText('К работе')
    expect(document.querySelector('.toasts')!.children.length).toBe(0)
    // агент перевёл задачу — App перечитал список, Board получил новый массив
    view.rerender(createElement(Board, {
      tasks: [moved], reload: () => {}, boardEdit: false, typeFilters: [], canceled: [],
    }))
    expect(document.querySelector('.toasts')!.children.length).toBe(0)
    expect(apiMock.revertTransition).not.toHaveBeenCalled()
    expect(apiMock.transition).not.toHaveBeenCalled()
  })

  it('test_ac3_failed_dnd: applied=false — bad-тост, тоста «Вернуть» нет, revert не зовётся', async () => {
    apiMock.transition.mockResolvedValue({ applied: false, reason: 'переход не по правилу' })
    renderToasts()
    await act(async () => { await applyDrop('AH-500', 'col-progress', 'В работе', dropEnv()) })
    expect(toastText()).toContain('Переход не применён: переход не по правилу')
    expect(screen.queryByRole('button', { name: 'Вернуть' })).toBeNull()
    expect(toastText()).not.toContain('Задача переведена')
    expect(apiMock.revertTransition).not.toHaveBeenCalled()
  })

  it('нет ребра в колонку — «Переход запрещён», тоста «Вернуть» нет', async () => {
    apiMock.task.mockResolvedValue(
      { ...card, gate: { allowed: ['done'], denied: [{ to: 'in_progress', reason: 'нет ребра' }] } })
    renderToasts()
    await act(async () => { await applyDrop('AH-500', 'col-progress', 'В работе', dropEnv()) })
    expect(toastText()).toContain('Переход запрещён')
    expect(screen.queryByRole('button', { name: 'Вернуть' })).toBeNull()
    expect(apiMock.revertTransition).not.toHaveBeenCalled()
  })

  it('переход в терминальный статус («Готово») — тоста «Вернуть» нет', async () => {
    renderToasts()
    await act(async () => { await applyDrop('AH-500', 'col-done', 'Готово', dropEnv()) })
    // обратная связь остаётся (plain-тост перевода), кнопки отката нет
    expect(toastText()).toContain('перевод в «Готово»')
    expect(screen.queryByRole('button', { name: 'Вернуть' })).toBeNull()
    expect(toastText()).not.toContain('Задача переведена')
  })
})
