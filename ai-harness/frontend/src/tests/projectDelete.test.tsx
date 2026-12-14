// Vitest: диалог удаления проекта и строка вкладки «Проекты»
// (AH-301, СТ FNR_17 §5.4.1; карта AC — СТ §5.4.1.7).
// Вкладка ходит через api-клиент (fetch) — подменяем глобальный fetch
// роутером метод+путь (образец checklist.test.tsx); тосты — через состояние
// модуля currentToasts() (надёжнее подмены модуля, checklist.test.tsx:4).
// jest-dom матчеры в рантайме не подключены (setup-файла нет) — проверки
// через truthiness и прямые свойства DOM (disabled).

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { Projects } from '../features/settings/tabs/ProjectsTab'
import { currentToasts } from '../shared/toast'

// ---------- данные
const PID = '11111111-1111-1111-1111-111111111111'
const proj = (over: Record<string, unknown> = {}) => ({
  id: PID, name: 'Песочница AH-301', mnemonic: 'DEL', baseBranch: 'main',
  path: '/tmp/del-301', isArchived: false, ...over,
})
const preview = (over: Record<string, unknown> = {}) => ({
  project: { id: PID, mnemonic: 'DEL', name: 'Песочница AH-301', path: '/tmp/del-301' },
  counts: { tasks: 3, openTasks: 1, runs: 5, chronicle: 12, psiDocuments: 2, relations: 1, activeRuns: 1 },
  crossProject: { relations: [], storyChildrenOutside: [], tasksInOutsideStories: [], psiLinks: [] },
  hasCrossProject: false,
  ...over,
})
const crossPreview = () => preview({
  crossProject: {
    relations: [{ id: 'r1', kind: 'blocked_by', direction: 'outgoing', task: 'DEL-1',
      otherTask: 'AH-2', otherTaskTitle: 'Чужая задача', otherProject: 'AH' }],
    storyChildrenOutside: [{ task: 'AH-3', taskTitle: 'Чужая в моей истории', otherProject: 'AH', story: 'DEL-9' }],
    tasksInOutsideStories: [{ task: 'DEL-4', story: 'AH-7', storyProject: 'AH' }],
    psiLinks: [{ story: 'AH-8', storyProject: 'AH', itemPosition: 3, linkKind: 'bug_task', task: 'DEL-1' }],
  },
  hasCrossProject: true,
})

// ---------- роутер fetch: метод+путь → ответ | 'hang' | 'reject'
interface Call { method: string; url: string; body?: Record<string, unknown> }
let calls: Call[] = []
let routes: (method: string, url: string, body?: Record<string, unknown>) =>
  { status: number; json: unknown } | 'hang' | 'reject' = () => ({ status: 500, json: {} })

function installFetch() {
  vi.stubGlobal('fetch', vi.fn(async (url: string | URL, init?: RequestInit) => {
    const method = (init?.method ?? 'GET').toUpperCase()
    const body = typeof init?.body === 'string' ? (JSON.parse(init.body) as Record<string, unknown>) : undefined
    calls.push({ method, url: String(url), body })
    const r = routes(method, String(url), body)
    if (r === 'reject') return Promise.reject(new TypeError('Failed to fetch'))
    if (r === 'hang') return new Promise(() => { /* DELETE висит — этапы хода */ })
    return { ok: r.status < 400, status: r.status, json: () => Promise.resolve(r.json) }
  }))
}

// типовой роутер: список + предпросмотр + DELETE по сценарию теста
function makeRouter(list: Record<string, unknown>[], opts: {
  previewJson?: Record<string, unknown> | { status: number; json: unknown }
  onDelete?: () => { status: number; json: unknown } | 'hang' | 'reject'
  /** смена списка после DELETE (503 → метка паузы с причиной «удаление проекта») */
  listAfterDelete?: Record<string, unknown>[]
} = {}) {
  let listNow = list
  routes = (method, url) => {
    if (method === 'GET' && url.includes('/delete-preview')) {
      const p = opts.previewJson
      return p && 'status' in p ? (p as { status: number; json: unknown }) : { status: 200, json: p ?? preview() }
    }
    if (method === 'GET' && /\/api\/v1\/projects\/?$/.test(url)) {
      return { status: 200, json: listNow }
    }
    if (method === 'DELETE') {
      const r = opts.onDelete?.() ?? { status: 200, json: { ok: true, deleted: { mnemonic: 'DEL', tasks: 3, runs: 5, stoppedRuns: 0, exportFile: 'DEL_20261213_120000.json' } } }
      if (opts.listAfterDelete) listNow = opts.listAfterDelete
      return r
    }
    return { status: 404, json: { message: `внезапный ${method} ${url}` } }
  }
}

const deleteCalls = () => calls.filter((c) => c.method === 'DELETE')
const listCalls = () => calls.filter((c) => c.method === 'GET' && /\/api\/v1\/projects\/?$/.test(c.url))

// строка проекта во вкладке: в каждом тесте ровно один проект
const rowEl = () => document.querySelector('.prov-row') as HTMLElement

// открыть диалог кликом по «Удалить» в строке и дождаться предпросмотра
async function openDialog() {
  await waitFor(() => expect(rowEl()).toBeTruthy())
  fireEvent.click(within(rowEl()).getByRole('button', { name: 'Удалить' }))
  const modal = await waitFor(() => {
    const m = document.querySelector('.modal')
    expect(m).toBeTruthy()
    return within(m as HTMLElement)
  })
  await modal.findByText(/Масштаб удаления/)
  return modal
}

const dialogDeleteBtn = (modal: ReturnType<typeof within>) =>
  modal.getByRole('button', { name: 'Удалить' }) as HTMLButtonElement
const dialogRetryBtn = (modal: ReturnType<typeof within>) =>
  modal.getByRole('button', { name: 'Повторить' }) as HTMLButtonElement
const mnemonicInput = (modal: ReturnType<typeof within>) =>
  modal.getByRole('textbox') as HTMLInputElement
const crossToggle = (modal: ReturnType<typeof within>) =>
  modal.getByRole('checkbox') as HTMLInputElement

beforeEach(() => {
  cleanup()
  calls = []
  currentToasts().length = 0
  window.HTMLElement.prototype.scrollTo = () => {}
  installFetch()
})

describe('Диалог удаления проекта (AH-301, СТ §5.4.1)', () => {
  it('delete_button_opens_dialog_no_request_before_confirm', async () => {
    makeRouter([proj()])
    render(<Projects />)
    await waitFor(() => expect(rowEl()).toBeTruthy())
    expect(listCalls()).toHaveLength(1)
    fireEvent.click(within(rowEl()).getByRole('button', { name: 'Удалить' }))
    // диалог виден СРАЗУ (НФТ-1), DELETE до подтверждения не уходит
    expect(document.querySelector('.modal')).toBeTruthy()
    expect(deleteCalls()).toHaveLength(0)
    const modal = await openDialog()
    expect(dialogDeleteBtn(modal).disabled).toBe(true) // до данных предпросмотра
    expect(deleteCalls()).toHaveLength(0)
    // масштаб из предпросмотра (AC-5.4.1.2): 7 чисел
    expect(modal.getByText(/Задачи: 3/)).toBeTruthy()
    expect(modal.getByText(/открытых: 1/)).toBeTruthy()
    expect(modal.getByText(/Прогоны: 5/)).toBeTruthy()
    expect(modal.getByText(/идущих: 1/)).toBeTruthy()
    expect(modal.getByText(/хроники: 12/)).toBeTruthy()
    expect(modal.getByText(/Документы ПСИ: 2/)).toBeTruthy()
    expect(modal.getByText(/Связи задач: 1/)).toBeTruthy()
    expect(deleteCalls()).toHaveLength(0)
  })

  it('mnemonic_gate_case_insensitive', async () => {
    makeRouter([proj()])
    render(<Projects />)
    const modal = await openDialog()
    const btn = dialogDeleteBtn(modal)
    expect(btn.disabled).toBe(true)
    fireEvent.change(mnemonicInput(modal), { target: { value: 'del' } }) // ниже регистром
    expect(btn.disabled).toBe(false)
    fireEvent.change(mnemonicInput(modal), { target: { value: 'DELX' } }) // не совпало
    expect(btn.disabled).toBe(true)
    fireEvent.change(mnemonicInput(modal), { target: { value: ' DEL ' } }) // trim + регистр
    expect(btn.disabled).toBe(false)
  })

  it('cross_project_list_and_mandatory_toggle', async () => {
    makeRouter([proj()], { previewJson: crossPreview() })
    render(<Projects />)
    const modal = await openDialog()
    // перечень по 4 группам с последствиями дословно (СТ 5.4.1.2 п.3b)
    modal.getByText(/связи будут удалены; задачи других проектов могут разблокироваться/)
    modal.getByText(/будут отвязаны от историй/)
    modal.getByText(/будут удалены; истории других проектов пересчитаются/)
    modal.getByText(/ссылки на задачи проекта будут очищены/)
    // обязательный отдельный переключатель
    const toggle = crossToggle(modal)
    expect(toggle.checked).toBe(false)
    fireEvent.change(mnemonicInput(modal), { target: { value: 'DEL' } })
    expect(dialogDeleteBtn(modal).disabled).toBe(true) // без отметки — недоступна
    fireEvent.click(toggle)
    expect(dialogDeleteBtn(modal).disabled).toBe(false)
    fireEvent.click(dialogDeleteBtn(modal))
    await waitFor(() => expect(deleteCalls()).toHaveLength(1))
    expect(deleteCalls()[0].body).toEqual({ confirm: 'DEL', acknowledgeCrossProject: true })
  })

  it('no_cross_project_no_toggle', async () => {
    makeRouter([proj()])
    render(<Projects />)
    const modal = await openDialog()
    expect(modal.queryByRole('checkbox')).toBeNull() // ни перечня, ни переключателя
    expect(modal.queryByText(/Понимаю последствия/)).toBeNull()
    fireEvent.change(mnemonicInput(modal), { target: { value: 'DEL' } })
    fireEvent.click(dialogDeleteBtn(modal))
    await waitFor(() => expect(deleteCalls()).toHaveLength(1))
    expect(deleteCalls()[0].body).toEqual({ confirm: 'DEL' }) // отметка не отправляется
  })

  it('stages_shown_dialog_stays_open_until_response', async () => {
    makeRouter([proj()], { onDelete: () => 'hang' })
    render(<Projects />)
    const modal = await openDialog()
    fireEvent.change(mnemonicInput(modal), { target: { value: 'DEL' } })
    fireEvent.click(dialogDeleteBtn(modal))
    // этапы по порядку, диалог не закрывается, обе кнопки блокируются
    await modal.findByText('Останавливаем агентов проекта…')
    expect(modal.getByText('Сохраняем копию и удаляем…')).toBeTruthy()
    expect(document.querySelector('.modal')).toBeTruthy()
    expect(dialogDeleteBtn(modal).disabled).toBe(true)
    expect((modal.getByRole('button', { name: 'Отмена' }) as HTMLButtonElement).disabled).toBe(true)
    expect(deleteCalls()).toHaveLength(1)
  })

  it('success_closes_dialog_toasts_export_file', async () => {
    makeRouter([proj()])
    render(<Projects />)
    const modal = await openDialog()
    fireEvent.change(mnemonicInput(modal), { target: { value: 'DEL' } })
    fireEvent.click(dialogDeleteBtn(modal))
    await waitFor(() => expect(document.querySelector('.modal')).toBeNull())
    expect(deleteCalls()).toHaveLength(1)
    // тост с именем файла копии (AC-5.4.1.6)
    const toastText = currentToasts().map((t) => t.text).join('\n')
    expect(toastText).toContain('Проект DEL удалён')
    expect(toastText).toContain('DEL_20261213_120000.json')
    // список перезагружен — проекта нет в списке (второй GET /projects)
    await waitFor(() => expect(listCalls().length).toBeGreaterThanOrEqual(2))
  })

  it('agents_not_stopped_503_retry_button_row_paused_label', async () => {
    makeRouter([proj()], {
      onDelete: () => ({ status: 503, json: { message: 'Агенты проекта не остановились за 75 секунд — проект оставлен на паузе. Повторите позже.', techDetail: 'runs_without_stop=1' } }),
      listAfterDelete: [proj({ isPaused: true, pausedAt: '2026-12-13T09:00:00Z', pausedBy: 'Демон', pauseReason: 'удаление проекта' })],
    })
    render(<Projects />)
    const modal = await openDialog()
    fireEvent.change(mnemonicInput(modal), { target: { value: 'DEL' } })
    fireEvent.click(dialogDeleteBtn(modal))
    // диалог открыт, текст ошибки, активная кнопка «Повторить»
    await modal.findByText(/не остановились за 75 секунд/)
    expect(document.querySelector('.modal')).toBeTruthy()
    const retry = dialogRetryBtn(modal)
    expect(retry.disabled).toBe(false)
    // список обновлён: метка паузы с причиной «удаление проекта» (AC-5.4.1.7)
    await waitFor(() => expect(listCalls().length).toBeGreaterThanOrEqual(2))
    await waitFor(() => expect(within(rowEl()).getByText(/на паузе с/)).toBeTruthy())
    expect(within(rowEl()).getByText(/удаление проекта/)).toBeTruthy()
    // повтор идемпотентен: тот же DELETE с тем же телом
    fireEvent.click(retry)
    await waitFor(() => expect(deleteCalls()).toHaveLength(2))
    expect(deleteCalls()[1].body).toEqual(deleteCalls()[0].body)
  })

  it('retry_after_503_honors_mnemonic_gate', async () => {
    // ревью A-1: «Повторить» связана тем же гейтом, что и «Удалить» — испорченная
    // мнемоника после 503 не уходит в заведомо невалидный DELETE
    makeRouter([proj()], {
      onDelete: () => ({ status: 503, json: { message: 'Агенты проекта не остановились за 75 секунд — проект оставлен на паузе. Повторите позже.', techDetail: 'runs_without_stop=1' } }),
      listAfterDelete: [proj({ isPaused: true, pausedAt: '2026-12-13T09:00:00Z', pausedBy: 'Демон', pauseReason: 'удаление проекта' })],
    })
    render(<Projects />)
    const modal = await openDialog()
    fireEvent.change(mnemonicInput(modal), { target: { value: 'DEL' } })
    fireEvent.click(dialogDeleteBtn(modal))
    await modal.findByText(/не остановились за 75 секунд/)
    const retry = dialogRetryBtn(modal)
    expect(retry.disabled).toBe(false)
    fireEvent.change(mnemonicInput(modal), { target: { value: 'XXX' } })
    expect(retry.disabled).toBe(true)
    // вернули (регистр не учитывается) — повтор снова доступен и уходит
    fireEvent.change(mnemonicInput(modal), { target: { value: 'del' } })
    expect(retry.disabled).toBe(false)
    fireEvent.click(retry)
    await waitFor(() => expect(deleteCalls()).toHaveLength(2))
    expect(deleteCalls()[1].body).toEqual({ confirm: 'del' })
  })

  it('validation_error_400_409_in_dialog', async () => {
    makeRouter([proj()], { onDelete: () => ({ status: 409, json: { message: 'Есть межпроектные связи — нужна отметка согласия' } }) })
    render(<Projects />)
    const modal = await openDialog()
    fireEvent.change(mnemonicInput(modal), { target: { value: 'DEL' } })
    fireEvent.click(dialogDeleteBtn(modal))
    // текст ошибки в диалоге, диалог остаётся открытым (СТ 5.4.1.2 п.9)
    await modal.findByText(/нужна отметка согласия/)
    expect(document.querySelector('.modal')).toBeTruthy()
  })

  it('network_drop_shows_no_response_text_list_refreshed', async () => {
    makeRouter([proj()], { onDelete: () => 'reject' })
    render(<Projects />)
    const modal = await openDialog()
    fireEvent.change(mnemonicInput(modal), { target: { value: 'DEL' } })
    fireEvent.click(dialogDeleteBtn(modal))
    await modal.findByText(/Ответ не получен — проверьте состояние проекта в списке и повторите/)
    expect(document.querySelector('.modal')).toBeTruthy() // диалог открыт
    await waitFor(() => expect(listCalls().length).toBeGreaterThanOrEqual(2)) // список обновлён
  })

  it('preview_error_shown_above_list_no_dialog', async () => {
    makeRouter([proj()], { previewJson: { status: 400, json: { message: 'Проект не найден' } } })
    render(<Projects />)
    await waitFor(() => expect(rowEl()).toBeTruthy())
    fireEvent.click(within(rowEl()).getByRole('button', { name: 'Удалить' }))
    // диалог не остаётся открытым, текст ошибки — над списком (СТ 5.4.1.2 п.11)
    await waitFor(() => expect(document.querySelector('.modal')).toBeNull())
    expect(screen.getByText('Проект не найден')).toBeTruthy()
    expect(deleteCalls()).toHaveLength(0)
  })

  it('row_shows_pause_label_and_path_icon', async () => {
    makeRouter([proj({
      isPaused: true, pausedAt: '2026-12-13T09:00:00Z', pausedBy: 'Иван',
      pauseReason: 'удаление проекта', pathStatus: 'missing', pathDetail: 'Папка не найдена',
    })])
    render(<Projects />)
    await waitFor(() => expect(rowEl()).toBeTruthy())
    const row = rowEl()
    const scope = within(row)
    // метка паузы: время, автор, причина (AC-5.4.1.8)
    expect(scope.getByText(/на паузе с/)).toBeTruthy()
    expect(scope.getByText(/Иван/)).toBeTruthy()
    expect(scope.getByText(/удаление проекта/)).toBeTruthy()
    // значок недоступного пути с подсказкой (переиспользование pathTooltip)
    const warn = row.querySelector('.path-warn') as HTMLElement
    expect(warn).toBeTruthy()
    expect(warn.getAttribute('title')).toContain('Папка не найдена')
  })
})
