// Vitest: строка проекта в боковой панели — пауза и индикаторы
// (AH-295, СТ FNR_17 §5.2.1; карта AC — dossier §8).
// Чистая логика слияния/подсказок — model без React (образец boardModel.test.ts),
// поведение строки — через App с моком api-клиента (тосты, поток, опрос).

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import type { ProjectRecord } from '../features/projects/projectRowModel'
// readFileSync стилей: @types/node объявлен в devDependencies (AH-293, 1b8dd5b),
// поэтому node:fs типопроводим независимо от types: vitest/globals + jest-dom
import { readFileSync } from 'node:fs'

// ---------- заглушки среды ДО импорта App (тянет store.ts → matchMedia/localStorage)
vi.stubGlobal('localStorage', {
  getItem: () => null,
  setItem: () => {},
  removeItem: () => {},
})
vi.stubGlobal('matchMedia', vi.fn((query: string) => ({
  matches: false,
  media: query,
  addEventListener: () => { /* узкий экран не тестируем */ },
  removeEventListener: () => {},
})))

// EventSource в jsdom нет — поток подменяем захватом экземпляра (runlog.test.tsx:14);
// scrollTo/scrollIntoView jsdom тоже не реализует (панель Eve, лог прогона)
window.HTMLElement.prototype.scrollTo = () => {}
window.HTMLElement.prototype.scrollIntoView = () => {}

// Слежу за витком «клик по ⚠ → вкладка Проекты»: вкладка монтирует ProjectsTab,
// который ходит сырым fetch с относительным URL (undici его не парсит).
// Овощная заглушка: любой fetch отвечает пустым списком.
vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => [] })))
interface FakeEs {
  url: string
  onopen: (() => void) | null
  onmessage: ((e: { data: string }) => void) | null
  onerror: (() => void) | null
  close: () => void
}
let esInstance: FakeEs | null = null
vi.stubGlobal('EventSource', class {
  url: string
  onopen: (() => void) | null = null
  onmessage: ((e: { data: string }) => void) | null = null
  onerror: (() => void) | null = null
  constructor(url: string) {
    this.url = url
    esInstance = this as unknown as FakeEs
  }
  close() { /* поток не закрываем */ }
})

// ---------- мок api-клиента: vi.mock поднимается наверх, данные — в state
const { apiMock, state } = vi.hoisted(() => {
  const state: {
    records: Record<string, unknown>[]
    live: Record<string, unknown>[]
    pauseCalls: { id: string; paused: boolean; reason: string | null }[]
    pauseImpl: ((id: string, paused: boolean, reason: string | null) => Promise<unknown>) | null
  } = { records: [], live: [], pauseCalls: [], pauseImpl: null }
  const apiMock = {
    projects: () => Promise.resolve(state.records),
    projectPassports: () => Promise.resolve({}),
    pipelineStatus: () =>
      Promise.resolve({
        warnings: [] as unknown[],
        paused: false,
        stopGraceSeconds: 180,
        daemonAlive: true,
        activeRuns: 0,
        stoppingRuns: 0,
        pausedProjects: 0,
        projects: state.live,
      }),
    requestProviders: () => Promise.resolve([]),
    tasks: () => Promise.resolve({ total: 0, items: [] }),
    notifications: () => Promise.resolve({ items: [] }),
    waiting: () => Promise.resolve({ items: [] }),
    // Board монтируется на виде «Доска» до применения hash — его загрузки глушим
    aliasColumns: () => Promise.resolve([]),
    task: () => Promise.resolve({ code: 'AH-1', title: 'Т', priority: 'medium', type: 'common_task', statusKey: 'todo' }),
    projectPause: (id: string, paused: boolean, reason: string | null = null) => {
      state.pauseCalls.push({ id, paused, reason })
      if (state.pauseImpl) return state.pauseImpl(id, paused, reason)
      // дефолт-успех: сервер переехал состояние — правит и список, и живой срез
      const meta = paused
        ? { isPaused: true, pausedAt: '2026-12-12T10:00:00+00:00', pausedBy: 'Алексей' }
        : { isPaused: false, pausedAt: null, pausedBy: null }
      state.records = state.records.map((r) => (r.id === id ? { ...r, ...meta } : r))
      state.live = state.live.map((r) =>
        (r as { mnemonic: string }).mnemonic === 'AH' ? { ...r, paused } : r)
      return Promise.resolve({ ok: true, paused, stopRequested: 3 })
    },
  }
  return { apiMock, state }
})
vi.mock('../api/client', () => ({ api: apiMock }))

// ---------- фикстуры данных
const rec = (over: Record<string, unknown> = {}) => ({
  id: 'p-1', name: 'ИИ-Конвейер', mnemonic: 'AH', isArchived: false, openCount: 4,
  isPaused: false, pausedAt: null, pausedBy: null, pauseReason: null,
  pathStatus: 'ok', pathDetail: null, ...over,
})
const lv = (over: Record<string, unknown> = {}) => ({
  mnemonic: 'AH', paused: false, stopping: false, pathStatus: 'ok',
  pathDetail: null, pathCheckedAt: null, ...over,
})

const { App } = await import('../app/App')
const model = await import('../features/projects/projectRowModel')
const { useApp } = await import('../app/store')
const { currentToasts } = await import('../shared/toast')

// сброс данных теста; esInstance живёт один на файл (started-флаг live.ts)
beforeEach(() => {
  state.records = [rec()]
  state.live = [lv()]
  state.pauseCalls = []
  state.pauseImpl = null
  window.location.hash = ''
  // стор — модульный: вид/вкладки предыдущего теста (напр. после клика ⚠)
  // не должны протекать в следующий
  useApp.setState({ view: 'board', settingsTab: 'flow', project: null, taskCode: null, taskPage: false })
})
afterEach(() => {
  cleanup()
  vi.useRealTimers()
})

// промисы эффектов (POST → then → перезагрузка списков) — до макрозадачи
const flush = () => act(async () => { await new Promise((r) => setTimeout(r, 0)) })

async function renderApp() {
  const utils = render(<App />)
  await flush()
  return utils
}

const row = (c: HTMLElement) => c.querySelector('.proj') as HTMLElement
const pauseBtn = (c: HTMLElement) => c.querySelector('.proj-pause') as HTMLElement
const warnIcon = (c: HTMLElement) => c.querySelector('.proj-ic.warn') as HTMLElement | null
const stopIcon = (c: HTMLElement) => c.querySelector('.proj-ic.stop') as HTMLElement | null

// ---------- чистая модель: слияние источников по mnemonic (dossier §5 п.2)

describe('projectRowModel', () => {
  it('merge: живой источник приоритетен по paused/stopping, мета паузы — из /projects', () => {
    const merged = model.mergeProjectStates(
      [rec({ isPaused: false, pausedAt: '2026-12-12T10:00:00+00:00', pausedBy: 'Алексей', pauseReason: 'Заморозка' }) as ProjectRecord],
      [lv({ paused: true, stopping: true })],
    )
    expect(merged).toHaveLength(1)
    const r = merged[0]
    expect(r.paused).toBe(true) // живой источник выигрывает у списка
    expect(r.stopping).toBe(true)
    expect(r.pausedAt).toBe('2026-12-12T10:00:00+00:00') // мета — из /projects
    expect(r.pausedBy).toBe('Алексей')
    expect(r.pauseReason).toBe('Заморозка')
    expect(r.openCount).toBe(4)
  })

  it('merge: без живого среза строка собирается из /projects, stopping=false', () => {
    const merged = model.mergeProjectStates(
      [rec({ isPaused: true, pathStatus: 'missing', pathDetail: 'нет каталога' }) as ProjectRecord],
      [],
    )
    expect(merged[0].paused).toBe(true)
    expect(merged[0].stopping).toBe(false)
    expect(merged[0].pathStatus).toBe('missing')
    expect(merged[0].pathDetail).toBe('нет каталога')
    expect(model.pathUnavailable(merged[0])).toBe(true)
  })

  it('подсказка строки: время, автор, причина (null → «причина не указана»)', () => {
    const base = model.mergeProjectStates(
      [rec({ isPaused: true, pausedAt: '2026-12-12T10:00:00+00:00', pausedBy: 'Алексей', pauseReason: null }) as ProjectRecord],
      [],
    )[0]
    const title = model.projectRowTitle(base, false)
    expect(title).toContain('Пауза')
    expect(title).toContain('Алексей')
    expect(title).toContain('2026') // время паузы названо
    expect(title).toContain('причина не указана')
    // удалённый автор (SET NULL) — подсказка не падает: «автор: —»
    const noAuthor = model.mergeProjectStates(
      [rec({ isPaused: true, pausedAt: null, pausedBy: null }) as ProjectRecord], [],
    )[0]
    expect(model.projectRowTitle(noAuthor, false)).toContain('автор: —')
    // причина, когда указана
    const withReason = model.mergeProjectStates(
      [rec({ isPaused: true, pausedAt: null, pausedBy: 'Eve', pauseReason: 'Заморозка зависимостей' }) as ProjectRecord], [],
    )[0]
    expect(model.projectRowTitle(withReason, false)).toContain('Заморозка зависимостей')
  })

  it('подсказка пути: unknown — значка нет и текст «Путь ещё не проверен»; ok — ничего', () => {
    const unknown = model.mergeProjectStates([rec({ pathStatus: 'unknown' }) as ProjectRecord], [])[0]
    expect(model.pathUnavailable(unknown)).toBe(false)
    expect(model.projectRowTitle(unknown, false)).toContain('Путь ещё не проверен')
    const ok = model.mergeProjectStates([rec({ pathStatus: 'ok' }) as ProjectRecord], [])[0]
    expect(model.projectRowTitle(ok, false)).not.toContain('Путь')
  })
})

// ---------- поведение строки через App

describe('project row via App', () => {
  it('pause_toggle_asks_confirmation_with_reason', async () => {
    const { container } = await renderApp()
    fireEvent.click(pauseBtn(container))
    // СТ §5.2.1.2 п.3: подтверждение с текстом СТ и обязательной причиной;
    // запроса паузы до подтверждения нет (фикс AH-352)
    expect(await screen.findByText(/Поставить проект .* на паузу\?/)).toBeTruthy()
    expect(state.pauseCalls).toEqual([])
    const confirmBtn = screen.getByRole('button', { name: 'Поставить на паузу' }) as HTMLButtonElement
    expect(confirmBtn.disabled).toBe(true) // причина обязательна
    fireEvent.change(screen.getByPlaceholderText('Причина паузы…'), {
      target: { value: 'Заморозка на релиз' },
    })
    fireEvent.click(confirmBtn)
    await flush()
    expect(state.pauseCalls).toEqual([
      { id: 'p-1', paused: true, reason: 'Заморозка на релиз' },
    ])
    expect(row(container).className).toContain('paused')
    // фильтр доски переключателем паузы не меняется
    expect(useApp.getState().project).toBeNull()
    // повторное нажатие — подтверждение возобновления, причина не нужна
    fireEvent.click(pauseBtn(container))
    expect(screen.getByText(/Возобновить проект/)).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: 'Возобновить' }))
    await flush()
    expect(state.pauseCalls).toEqual([
      { id: 'p-1', paused: true, reason: 'Заморозка на релиз' },
      { id: 'p-1', paused: false, reason: null },
    ])
    expect(row(container).className).not.toContain('paused')
  })

  it('row_tooltip_names_time_author_reason', async () => {
    state.records = [rec({
      isPaused: true, pausedAt: '2026-12-12T10:00:00+00:00', pausedBy: 'Алексей', pauseReason: null,
    })]
    state.live = [lv({ paused: true })]
    const { container } = await renderApp()
    const title = row(container).title
    expect(title).toContain('Пауза')
    expect(title).toContain('Алексей')
    expect(title).toContain('2026')
    expect(title).toContain('причина не указана')
  })

  it('unavailable_path_icon_tooltip_and_goto', async () => {
    state.records = [rec({ pathStatus: 'missing', pathDetail: 'Каталог не найден', pathCheckedAt: '2026-12-12T09:00:00+00:00' })]
    state.live = [lv({ pathStatus: 'missing', pathDetail: 'Каталог не найден', pathCheckedAt: '2026-12-12T09:00:00+00:00' })]
    useApp.getState().setProject('AH') // проект выбран — клик по значку не должен его снять
    const { container } = await renderApp()
    const icon = warnIcon(container)
    expect(icon).not.toBeNull()
    expect(icon!.title).toContain('Каталог не найден')
    expect(icon!.title).toContain('проверено')
    fireEvent.click(icon!)
    expect(window.location.hash).toBe('#settings/projects')
    expect(useApp.getState().project).toBe('AH') // выбор проекта значком не сбрасывается
  })

  it('unknown_path_no_icon_hint', async () => {
    state.records = [rec({ pathStatus: 'unknown' })]
    state.live = [lv({ pathStatus: 'unknown' })]
    const { container } = await renderApp()
    expect(warnIcon(container)).toBeNull() // значка нет
    expect(row(container).title).toContain('Путь ещё не проверен') // только подсказка
  })

  it('stopping_icon_disappears_when_runs_closed', async () => {
    const { container } = await renderApp()
    expect(stopIcon(container)).toBeNull()
    act(() => {
      esInstance!.onmessage!({ data: JSON.stringify({ tasks: [], projects: [lv({ stopping: true })] }) })
    })
    expect(stopIcon(container)).not.toBeNull() // идущая остановка
    act(() => {
      esInstance!.onmessage!({ data: JSON.stringify({ tasks: [], projects: [lv()] }) })
    })
    expect(stopIcon(container)).toBeNull() // прогоны закрыты — значок исчез
  })

  it('pause_and_path_show_both_indicators', async () => {
    state.records = [rec({ pathStatus: 'missing', pathDetail: 'Каталог не найден', pathCheckedAt: '2026-12-12T09:00:00+00:00' })]
    state.live = [lv({ paused: true, pathStatus: 'missing', pathDetail: 'Каталог не найден', pathCheckedAt: '2026-12-12T09:00:00+00:00' })]
    const { container } = await renderApp()
    expect(warnIcon(container)).not.toBeNull() // недоступный путь
    expect(pauseBtn(container)).not.toBeNull() // переключатель паузы
    expect(row(container).className).toContain('paused') // и тонирование
  })

  it('pause_toast_counts_agents_to_stop', async () => {
    const before = currentToasts().length
    const { container } = await renderApp()
    fireEvent.click(pauseBtn(container))
    fireEvent.change(screen.getByPlaceholderText('Причина паузы…'), { target: { value: 'техпауза' } })
    fireEvent.click(screen.getByRole('button', { name: 'Поставить на паузу' }))
    await flush()
    const added = currentToasts().slice(before)
    expect(added.some((t) => t.kind === 'ok' && t.text.includes('AH') && t.text.includes('3'))).toBe(true)
  })

  it('error_rolls_back_row_and_toasts', async () => {
    state.pauseImpl = async () => { throw new Error('упс: проект заблокирован') }
    const before = currentToasts().length
    const { container } = await renderApp()
    fireEvent.click(pauseBtn(container))
    fireEvent.change(screen.getByPlaceholderText('Причина паузы…'), { target: { value: 'почему нет' } })
    fireEvent.click(screen.getByRole('button', { name: 'Поставить на паузу' }))
    expect(row(container).className).toContain('paused') // оптимистично встал
    await flush()
    expect(row(container).className).not.toContain('paused') // ошибка — строка откатилась
    const added = currentToasts().slice(before)
    expect(added.some((t) => t.kind === 'bad' && t.text.includes('упс'))).toBe(true)
    expect(state.pauseCalls).toHaveLength(1)
  })

  it('cross_tab_pause_arrives_via_stream', async () => {
    const { container } = await renderApp()
    expect(row(container).className).not.toContain('paused')
    act(() => {
      esInstance!.onmessage!({
        data: JSON.stringify({ tasks: [], projects: [lv({ paused: true })] }),
      })
    })
    expect(row(container).className).toContain('paused') // ≤2 с по событию
    // аддитивность: сообщение без раздела projects не сбрасывает состояние
    act(() => {
      esInstance!.onmessage!({ data: JSON.stringify({ tasks: [] }) })
    })
    expect(row(container).className).toContain('paused')
  })

  it('poll_fallback_refreshes_row', async () => {
    vi.useFakeTimers()
    const { container } = render(<App />)
    await act(async () => {}) // первый тик опроса
    expect(row(container).className).not.toContain('paused')
    state.live = [lv({ paused: true })] // «другая вкладка» поменяла паузу в базе
    await act(async () => { await vi.advanceTimersByTimeAsync(60000) })
    expect(row(container).className).toContain('paused') // ≤60 с фолбэком
  })

  it('archived_hidden_board_filter_untouched', async () => {
    state.records = [rec(), rec({ id: 'p-2', mnemonic: 'ARC', name: 'Архивный', isArchived: true })]
    const { container } = await renderApp()
    const rows = container.querySelectorAll('.proj')
    expect(rows).toHaveLength(1) // архив скрыт как сегодня
    expect(rows[0].textContent).toContain('AH')
  })

  it('paused_row_tint_is_amber', async () => {
    state.live = [lv({ paused: true })]
    const { container } = await renderApp()
    expect(row(container).className).toContain('paused')
    // тонирование именно янтарное: правило читается из styles.css как текст;
    // сегмент собирается динамически — иначе vite перепишет new URL в ассет
    const seg = ['../', 'styles.css'].join('')
    const css = readFileSync(new URL(seg, import.meta.url), 'utf8')
    const rule = /\.proj\.paused\{[^}]*\}/.exec(css)
    expect(rule).not.toBeNull() // правило тонирования существует
    expect(rule![0]).toContain('--warn') // янтарная пара
    expect(rule![0]).not.toContain('--danger') // красный — только глобальная пауза
  })
})
