// Vitest: панель «Прогоны» (RunLogPanel) честно различает «лог удалён
// хранением» и «Лог пуст.» — регресс бага 26.11.2026: чипы прогонов старше
// окна retention читались как сломанные (VITRINA-35).

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'

// Первый vi.mock в тестах фронтенда: RunLogPanel ходит в api-клиент.
// jsdom без EventSource и scrollIntoView — панель без активного прогона
// поток не создаёт, но клик по чипу зовёт scrollIntoView через rAF.
vi.stubGlobal('EventSource', class {})
window.HTMLElement.prototype.scrollIntoView = () => {}
vi.stubGlobal('requestAnimationFrame', (cb: (t: number) => void) =>
  setTimeout(() => cb(0), 0) as unknown as number)

vi.mock('../api/client', () => {
  const mk = (id: string, logPruned: boolean, extra: Record<string, unknown> = {}) => ({
    id, attempt: 1, running: false, stale: false, outcome: 'success', agent: 'Тестировщик',
    startedAt: '2026-10-30T07:00:09.592282+00:00', heartbeatAt: null,
    finishedAt: '2026-10-30T07:41:11.057698+00:00', statusKey: 'in_testing',
    input: 1, output: 2, cache: 3, tokens: 6, lastContextTokens: 0,
    modelUsed: null, connectionName: null, logPruned, logRetentionDays: 7, ...extra,
  })
  return {
    api: {
      runs: async (code: string) => code === 'RICH-1'
        ? [mk('rich-run', false, { modelUsed: 'claude-sonnet-4-6', lastContextTokens: 42000 })]
        : code === 'TRUNC-1'
          ? [mk('trunc-run', false)]
          : [mk('old-run', true), mk('new-run', false)],
      runOutput: async () => 'ПОЛНЫЙ ЛОГ ТЕСТА',
      runLog: async (runId: string) => runId === 'trunc-run'
        ? {
          items: [
            {
              seq: 1, kind: 'tool', text: 'Bash',
              data: { tool: 'Bash', tool_use_id: 'u9', input: { command: 'pytest -q' } },
              at: '2026-12-21T09:00:11Z',
            },
            {
              seq: 2, kind: 'tool_result',
              text: '[Вывод обрезан: показано 10000 из 84200 симв.',
              data: { tool_use_id: 'u9', is_error: false, truncated: true, original_chars: 84200 },
              at: '2026-12-21T09:00:12Z',
            },
          ],
          last: 2,
        }
        : runId === 'rich-run'
        ? {
          items: [
            {
              seq: 1, kind: 'thinking',
              text: '### План\nПроверю `api.py`:\n```python\nprint(42)\n```',
              data: null, at: '2026-10-30T07:00:10Z',
            },
            {
              seq: 2, kind: 'tool', text: 'Bash',
              data: { tool: 'Bash', tool_use_id: 'u1', input: { command: 'pytest -q' } },
              at: '2026-10-30T07:00:11Z',
            },
            {
              seq: 3, kind: 'tool_result', text: '\x1b[32m12 passed\x1b[0m',
              data: { tool_use_id: 'u1', is_error: false },
              at: '2026-10-30T07:00:12Z',
            },
            {
              seq: 4, kind: 'tool', text: 'Edit',
              data: {
                tool: 'Edit', tool_use_id: 'u2',
                input: { file_path: 'src/app.py', old_string: 'x = 1', new_string: 'x = 2' },
              },
              at: '2026-10-30T07:00:13Z',
            },
            {
              seq: 5, kind: 'tool_result', text: 'ok',
              data: { tool_use_id: 'u2', is_error: false },
              at: '2026-10-30T07:00:14Z',
            },
            {
              seq: 6, kind: 'policy',
              text: 'auto_mode: внешняя запись (разрешено автоматически)',
              data: null, at: '2026-10-30T07:00:15Z',
            },
          ],
          last: 6,
        }
        : { items: [], last: 0 },
      interrupt: async () => ({ ok: true }),
    },
  }
})

import { RunLogPanel } from '../features/task-card/RunLogPanel'

beforeEach(() => cleanup())

describe('RunLogPanel: лог удалён хранением ≠ Лог пуст', () => {
  it('прогон старше окна — тултип чипа и честное сообщение вместо «Лог пуст.»', async () => {
    render(<RunLogPanel code="VITRINA-35" />)
    // старый прогон выбран по умолчанию (последний в списке)
    expect(
      await screen.findByText('Лог удалён хранением: сырые строки хранятся 7 дн. Итог прогона — в хронике задачи.'),
    ).toBeTruthy()
    const chip = screen.getByTitle('Лог удалён хранением (7 дн.) — итог прогона в хронике задачи')
    expect(chip.className).toContain('rl-run')
  })

  it('свежий прогон без строк — по-прежнему «Лог пуст.»', async () => {
    render(<RunLogPanel code="VITRINA-35" />)
    await screen.findByText(/Лог удалён хранением/)
    fireEvent.click(screen.getByTitle('Показать лог прогона'))
    expect(await screen.findByText('Лог пуст.')).toBeTruthy()
    expect(screen.queryByText(/Лог удалён хранением/)).toBeNull()
  })
})

describe('RunLogPanel v2 (FNR-21 FR-8.2): markdown, tool cards, фильтры и модель', () => {
  it('рендерит markdown, парные карточки Bash/Edit, очистку ANSI, фильтры и чип модели', async () => {
    const { container } = render(<RunLogPanel code="RICH-1" />)
    // Чип прогона показывает модель и последнее окно контекста
    expect(await screen.findByText(/claude-sonnet-4-6/)).toBeTruthy()
    expect(screen.getByText(/окно 42/)).toBeTruthy()

    // Markdown в thinking: заголовок h3, inline <code>, fenced codeblock с заголовком языка
    expect(container.querySelector('.rl-md h3')?.textContent).toBe('План')
    expect(container.querySelector('.rl-md code')?.textContent).toBe('api.py')
    expect(container.querySelector('.md-code-head')?.textContent).toBe('python')

    // Bash tool_pair: команда (в summary и терминале) и очищенный от ANSI вывод
    expect(screen.getAllByText(/\$ pytest -q/).length).toBeGreaterThanOrEqual(2)
    expect(container.textContent).toContain('12 passed')
    expect(container.textContent).not.toContain('\x1b[32m')

    // Edit tool_pair: diff-строки -/+
    expect(container.querySelector('.rl-diff-del')?.textContent).toContain('x = 1')
    expect(container.querySelector('.rl-diff-add')?.textContent).toContain('x = 2')

    // Фильтр по категории «Политика / Вопросы» скрывает thinking/tool и оставляет policy
    fireEvent.click(screen.getByRole('button', { name: /Политика \/ Вопросы/ }))
    expect(screen.getByText(/auto_mode:/)).toBeTruthy()
    expect(container.querySelector('.rl-md h3')).toBeNull()

    // Поиск внутри лога
    fireEvent.click(screen.getByRole('button', { name: /^Всё/ }))
    fireEvent.change(screen.getByPlaceholderText('Поиск по логу…'), { target: { value: 'pytest' } })
    expect(screen.getAllByText(/\$ pytest -q/).length).toBeGreaterThanOrEqual(2)
    expect(screen.queryByText(/auto_mode:/)).toBeNull()
  })
})

describe('RunLogPanel: FR-8.1 полный вывод обрезанного инструмента', () => {
  it('кнопка «Показать полностью» подгружает spill-файл по tool_use_id', async () => {
    render(<RunLogPanel code="TRUNC-1" />)
    const btn = await screen.findByRole('button', { name: /Показать полностью \(~82 КБ\)/ })
    fireEvent.click(btn)
    expect(await screen.findByText('ПОЛНЫЙ ЛОГ ТЕСТА')).toBeTruthy()
    expect(screen.queryByRole('button', { name: /Показать полностью/ })).toBeNull()
  })
})
