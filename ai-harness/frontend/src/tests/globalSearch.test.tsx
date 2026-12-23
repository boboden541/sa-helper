// Vitest: глобальная строка поиска в шапке (AH-382, история AH-381).
// GlobalSearch рендерится напрямую с продакшен-компонентом тостов (паттерн
// undoToast.test.ts:3-5); api — vi.mock по контракту GET /api/v1/search
// (vi.hoisted + vi.mock('../api/client')). Fake timers — debounce 300 мс
// и отложенные ответы (устаревший позже свежего). navigate — настоящий
// navigate стора (store.ts:73-76): hash меняется по-настоящему, как в
// collapsedCanceled.test.tsx:160-170. jsdom не умеет window.matchMedia,
// а store.ts читает его при создании стора — заглушка ДО импорта
// (паттерн narrowFilters.test.tsx).

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { useState } from 'react'
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { Toasts } from '../shared/toasts'
import { currentToasts } from '../shared/toast'

const { apiMock } = vi.hoisted(() => ({ apiMock: { search: vi.fn() } }))
vi.mock('../api/client', () => ({ api: apiMock }))

// В node localStorage без файла нерабочий и затирает jsdom-овский — даём пустой.
vi.stubGlobal('localStorage', {
  getItem: () => null,
  setItem: () => {},
  removeItem: () => {},
})
vi.stubGlobal('matchMedia', vi.fn(() => ({
  matches: false, media: '',
  addEventListener: () => {}, removeEventListener: () => {},
})))
const { GlobalSearch } = await import('../features/search/GlobalSearch')
const { useApp } = await import('../app/store')

// Фикстура ответа по контракту AH-381 BE: три группы + tookMs; q «поиск»
// входит в заголовок задачи — у группы «Задачи» подсветка на клиенте
const FOUND = {
  tasks: [{ code: 'AH-311', title: 'Глобальный поиск в шапке', statusKey: 'in_progress',
    statusLabel: 'В работе', project: 'AH', type: 'common_task' }],
  artifacts: [{ taskCode: 'AH-300', taskTitle: 'Отчёт по разработке', statusKey: 'done',
    statusLabel: 'Завершено', kind: 'dev_report', version: 2,
    snippet: { before: 'реализовать ', hit: 'поиск', after: ' в шапке' } }],
  comments: [{ taskCode: 'AH-290', taskTitle: 'Черновик поиска', statusKey: 'todo',
    statusLabel: 'К работе', author: 'eve', authorType: 'agent',
    createdAt: '2026-12-20T10:00:00Z',
    snippet: { before: 'проверил ', hit: 'поиск', after: ' на стенде' } }],
  tookMs: 12,
}
const EMPTY = { tasks: [], artifacts: [], comments: [], tookMs: 3 }

// value/onChange живут снаружи (как query в App) — обёртка с состоянием;
// navigate — настоящий из стора, клик меняет window.location.hash
function Harness() {
  const [q, setQ] = useState('')
  const navigate = useApp((s) => s.navigate)
  return (
    <div>
      <GlobalSearch value={q} onChange={setQ} navigate={navigate} />
      <Toasts />
    </div>
  )
}

async function typeAndSearch(text: string): Promise<void> {
  fireEvent.change(screen.getByLabelText('Поиск задач'), { target: { value: text } })
  await act(async () => { vi.advanceTimersByTime(300) })
}

beforeEach(() => {
  cleanup()
  vi.useRealTimers()
  currentToasts().length = 0
  window.location.hash = ''
  vi.clearAllMocks()
  apiMock.search.mockReset()
})

describe('глобальный поиск в шапке (AH-382)', () => {
  it('test_groups_render: ввод ≥2 символов (debounce 300 мс) → api.search с финальным q, три группы со сниппетами и подсветкой hit', async () => {
    vi.useFakeTimers()
    apiMock.search.mockResolvedValue(FOUND)
    render(<Harness />)
    fireEvent.change(screen.getByLabelText('Поиск задач'), { target: { value: 'поиск' } })
    // debounce ещё не истёк — запроса нет
    expect(apiMock.search).not.toHaveBeenCalled()
    await act(async () => { vi.advanceTimersByTime(300) })
    expect(apiMock.search).toHaveBeenCalledTimes(1)
    expect(apiMock.search).toHaveBeenCalledWith('поиск')
    // три группы с заголовками «Задачи / Отчёты / Комментарии»
    expect(screen.getByText('Задачи')).toBeTruthy()
    expect(screen.getByText('Отчёты')).toBeTruthy()
    expect(screen.getByText('Комментарии')).toBeTruthy()
    // подсветка hit → <mark>: у задачи первое вхождение q в заголовке,
    // у отчёта и комментария — hit сниппета из ответа
    const marks = [...document.querySelectorAll('.gs-drop mark')]
    expect(marks.length).toBe(3)
    expect(marks.map((m) => m.textContent)).toEqual(['поиск', 'поиск', 'поиск'])
    // сниппеты с before/after — у отчёта и комментария
    expect(document.querySelectorAll('.gs-snippet').length).toBe(2)
    expect(document.querySelector('.gs-snippet')!.textContent).toContain('реализовать')
    // под результатом строка «код · статус» (statusLabel из ответа)
    const metaOf = (code: string) =>
      document.querySelector(`.gs-row[data-code="${code}"] .gs-meta`)!.textContent
    expect(metaOf('AH-311')).toBe('AH-311 · В работе')
    expect(metaOf('AH-300')).toBe('AH-300 · Завершено')
    expect(metaOf('AH-290')).toBe('AH-290 · К работе')
    // комментарий агента помечен «агент»
    expect(screen.getByText('агент')).toBeTruthy()
  })

  it('test_click_opens_task_card: клик по результату каждой из групп меняет hash на #<код>, дропдаун закрыт', async () => {
    vi.useFakeTimers()
    apiMock.search.mockResolvedValue(FOUND)
    render(<Harness />)
    // группа «Задачи»
    await typeAndSearch('поиск')
    fireEvent.click(document.querySelector('.gs-row[data-code="AH-311"]') as HTMLElement)
    expect(window.location.hash).toBe('#AH-311')
    expect(document.querySelector('.gs-drop')).toBeNull()
    // группа «Отчёты»: новый запрос переоткрывает дропдаун
    await typeAndSearch('отчёт')
    fireEvent.click(document.querySelector('.gs-row[data-code="AH-300"]') as HTMLElement)
    expect(window.location.hash).toBe('#AH-300')
    expect(document.querySelector('.gs-drop')).toBeNull()
    // группа «Комментарии»
    await typeAndSearch('комментарий')
    fireEvent.click(document.querySelector('.gs-row[data-code="AH-290"]') as HTMLElement)
    expect(window.location.hash).toBe('#AH-290')
    expect(document.querySelector('.gs-drop')).toBeNull()
  })

  it('test_debounce_and_stale: быстрый ввод un…undo → один запрос с финальным q; устаревший ответ позже свежего не перезаписывает выдачу', async () => {
    vi.useFakeTimers()
    const pending = new Map<string, (v: unknown) => void>()
    apiMock.search.mockImplementation((q: string) =>
      new Promise((resolve) => { pending.set(q, resolve) }))
    render(<Harness />)
    const input = screen.getByLabelText('Поиск задач')
    // быстрый ввод «un…undo»: между нажатиями меньше 300 мс — debounce
    // схлопывает всё в один запрос с финальным q
    fireEvent.change(input, { target: { value: 'u' } })
    act(() => { vi.advanceTimersByTime(120) })
    fireEvent.change(input, { target: { value: 'un' } })
    act(() => { vi.advanceTimersByTime(120) })
    fireEvent.change(input, { target: { value: 'und' } })
    act(() => { vi.advanceTimersByTime(120) })
    fireEvent.change(input, { target: { value: 'undo' } })
    await act(async () => { vi.advanceTimersByTime(300) })
    expect(apiMock.search).toHaveBeenCalledTimes(1)
    expect(apiMock.search).toHaveBeenCalledWith('undo')
    // заголовки ответов без вхождения q — цельный текстовый узел в .gs-title
    await act(async () => { pending.get('undo')!({ ...FOUND, tasks: [{ ...FOUND.tasks[0], title: 'Выдача первая' }] }) })
    expect(screen.getByText('Выдача первая')).toBeTruthy()
    // два новых запроса подряд; «und» остаётся в полёте, пока отвечают «undo2»
    await typeAndSearch('und')
    await typeAndSearch('undo2')
    await act(async () => { pending.get('undo2')!({ ...FOUND, tasks: [{ ...FOUND.tasks[0], title: 'Выдача свежая' }] }) })
    expect(screen.getByText('Выдача свежая')).toBeTruthy()
    // устаревший ответ «und» приходит ПОСЛЕ свежего — seq-гард: не перезаписывает
    await act(async () => { pending.get('und')!({ ...FOUND, tasks: [{ ...FOUND.tasks[0], title: 'Выдача устаревшая' }] }) })
    expect(screen.queryByText('Выдача устаревшая')).toBeNull()
    expect(screen.getByText('Выдача свежая')).toBeTruthy()
    expect(apiMock.search).toHaveBeenCalledTimes(3)
  })

  it('test_empty_result_message: пустые группы → «Ничего не найдено по „<q>“»', async () => {
    vi.useFakeTimers()
    apiMock.search.mockResolvedValue(EMPTY)
    render(<Harness />)
    await typeAndSearch('где')
    expect(apiMock.search).toHaveBeenCalledWith('где')
    expect(screen.getByText('Ничего не найдено по „где“')).toBeTruthy()
    expect(document.querySelector('.gs-row')).toBeNull()
  })

  it('test_short_query_no_request: 1 символ → api.search НЕ вызывается; ошибка api → bad-тост, поле остаётся рабочим', async () => {
    vi.useFakeTimers()
    apiMock.search.mockRejectedValue(new Error('сеть недоступна'))
    render(<Harness />)
    const input = screen.getByLabelText('Поиск задач')
    // 1 символ: debounce истёк, запроса нет, дропдауна нет
    fireEvent.change(input, { target: { value: 'u' } })
    await act(async () => { vi.advanceTimersByTime(600) })
    expect(apiMock.search).not.toHaveBeenCalled()
    expect(document.querySelector('.gs-drop')).toBeNull()
    // ошибка api — тихий bad-тост, продакшен-компонент Toasts его рисует
    await typeAndSearch('un')
    expect(currentToasts().some((t) => t.kind === 'bad' && t.text === 'сеть недоступна')).toBe(true)
    expect(screen.getByText('сеть недоступна')).toBeTruthy()
    // поле остаётся рабочим: ввод принимается, следующий запрос уходит
    fireEvent.change(input, { target: { value: 'undo' } })
    expect((input as HTMLInputElement).value).toBe('undo')
    await act(async () => { vi.advanceTimersByTime(300) })
    expect(apiMock.search).toHaveBeenLastCalledWith('undo')
  })

  it('Esc и клик мимо закрывают дропдаун (постановка п.6)', async () => {
    vi.useFakeTimers()
    apiMock.search.mockResolvedValue(FOUND)
    render(<Harness />)
    await typeAndSearch('поиск')
    expect(document.querySelector('.gs-drop')).toBeTruthy()
    // Esc
    fireEvent.keyDown(screen.getByLabelText('Поиск задач'), { key: 'Escape' })
    expect(document.querySelector('.gs-drop')).toBeNull()
    // дропдаун снова открывается свежим ответом
    await typeAndSearch('отчёт')
    expect(document.querySelector('.gs-drop')).toBeTruthy()
    // клик мимо поля
    fireEvent.mouseDown(document.body)
    expect(document.querySelector('.gs-drop')).toBeNull()
  })
})
