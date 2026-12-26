// Vitest: чеклист не превращает ошибку загрузки в «пустой список» — правки
// при незагруженном состоянии не сохраняются (раньше PUT затирал реальный
// чеклист, анализ 11.11.2026). Тосты проверяем через состояние модуля
// (currentToasts) — надёжнее подмены модуля.

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { ChecklistBlock } from '../features/task-card/parts/ChecklistBlock'
import { currentToasts } from '../shared/toast'

const fetchCalls: { url: string; init?: RequestInit }[] = []

function mockFetch(ok: boolean) {
  fetchCalls.length = 0
  vi.stubGlobal('fetch', (url: string, init?: RequestInit) => {
    fetchCalls.push({ url, init })
    const isGet = (init?.method ?? 'GET') === 'GET'
    const body = ok && isGet ? JSON.stringify({ items: [{ kind: 'item', text: 'пункт', status: 'todo' }] }) : ''
    return Promise.resolve({ ok, status: ok ? 200 : 500, json: () => Promise.resolve(body ? JSON.parse(body) : {}) })
  })
}

beforeEach(() => {
  cleanup()
  fetchCalls.length = 0
})

describe('ChecklistBlock', () => {
  it('ошибка загрузки → тост, сохранение заблокировано, PUT не уходит', async () => {
    mockFetch(false)
    render(<ChecklistBlock code="AH-1" kind="developer" title="План разработки" />)
    await waitFor(() =>
      expect(currentToasts().some((t) => t.text.includes('не загружен'))).toBe(true),
    )
    fireEvent.click(screen.getByRole('button', { name: 'Текстовый режим' }))
    const ta = screen.getByRole('textbox') as HTMLTextAreaElement
    fireEvent.change(ta, { target: { value: '- затирающий пункт' } })
    fireEvent.blur(ta)
    await waitFor(() =>
      expect(currentToasts().some((t) => t.text.includes('правки не сохраняются'))).toBe(true),
    )
    expect(fetchCalls.filter((c) => c.init?.method === 'PUT')).toHaveLength(0)
  })

  it('успешная загрузка рендерит пункты, правка сохраняется', async () => {
    mockFetch(true)
    render(<ChecklistBlock code="AH-2" kind="developer" title="План разработки" />)
    await waitFor(() => expect(screen.getByText('пункт')).toBeTruthy())
    fireEvent.click(screen.getByRole('button', { name: 'Текстовый режим' }))
    const ta = screen.getByRole('textbox') as HTMLTextAreaElement
    fireEvent.change(ta, { target: { value: '- пункт\nx готовый' } })
    fireEvent.blur(ta)
    await waitFor(() => expect(fetchCalls.some((c) => c.init?.method === 'PUT')).toBe(true))
  })

  it('FNR-21 FR-1.3: живые обновления liveItems обновляют чеклист и активный шаг без перезагрузки', async () => {
    mockFetch(true)
    const { container, rerender } = render(
      <ChecklistBlock code="AH-LIVE" kind="developer" title="План разработки" isRunning />,
    )
    await waitFor(() => expect(screen.getByText('пункт')).toBeTruthy())

    rerender(
      <ChecklistBlock
        code="AH-LIVE"
        kind="developer"
        title="План разработки"
        isRunning
        liveItems={[
          { kind: 'item', text: 'Написать API', status: 'done' },
          { kind: 'item', text: 'Написать тесты', status: 'in_progress' },
        ]}
      />,
    )
    await waitFor(() => expect(screen.getByText('Написать API')).toBeTruthy())
    expect(screen.getByText('Написать тесты')).toBeTruthy()
    expect(screen.getByText('в работе: 1')).toBeTruthy()
    expect(screen.getByText('1/2')).toBeTruthy()
    expect(container.querySelector('.cl-row.is-active')).toBeTruthy()
  })

  it('FNR-22: «не выполнено» — свой значок и причина, в счётчик сделанного не входит', async () => {
    fetchCalls.length = 0
    vi.stubGlobal('fetch', (url: string, init?: RequestInit) => {
      fetchCalls.push({ url, init })
      const items = [
        { kind: 'item', text: 'код', status: 'done', reason: null },
        { kind: 'item', text: 'e2e', status: 'not_done', reason: 'лимит ходов, не запускались' },
        { kind: 'item', text: 'старый шаг', status: 'closed', reason: null },
      ]
      return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ items }) })
    })
    const { container } = render(<ChecklistBlock code="AH-ND" kind="tester" title="Чек-лист" />)
    await waitFor(() => expect(screen.getByText('Причина: лимит ходов, не запускались')).toBeTruthy())
    expect(screen.getByText('не выполнено')).toBeTruthy()
    expect(container.querySelector('.cbx.cbx-not-done')?.textContent).toBe('?')
    expect(screen.getByText('2/3')).toBeTruthy()
    // правка соседнего пункта не теряет причину: текст PUT несёт « — причина»
    fireEvent.click(screen.getByRole('button', { name: 'Текстовый режим' }))
    const ta = screen.getByRole('textbox') as HTMLTextAreaElement
    expect(ta.value).toContain('? e2e — лимит ходов, не запускались')
  })
})
