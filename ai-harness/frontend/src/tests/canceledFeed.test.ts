// Vitest: источник данных свёрнутой колонки «Отменено» (AH-191, T5).
// Запрос один — api.tasks({ project, status: 'canceled', limit: '200' });
// FastAPI молча игнорирует неизвестные query-параметры, поэтому «параметр не
// поддержан» видно только по содержимому ответа: если в нём есть элемент со
// statusKey !== 'canceled' — бэкенд ещё не умеет status (T4/AH-190 не слита) и
// тот же сырой список фильтруется на клиенте. Второй запрос не нужен.

import { describe, expect, it } from 'vitest'
import type { TaskCard } from '../api/client'
import { canceledOnly } from '../features/board/canceledFeed'

const card = (code: string, statusKey: string): TaskCard => ({
  code, title: code, priority: 'medium', type: 'common_task', statusKey,
})

describe('canceledOnly: fallback detection by response contents', () => {
  it('test_ac_t5_fallback_mixed: ответ с чужими статусами — бэкенд игнорировал status, фильтруем клиентски', () => {
    const raw = [card('A-1', 'canceled'), card('A-2', 'todo'), card('A-3', 'canceled'), card('A-4', 'in_progress')]
    expect(canceledOnly(raw).map((c) => c.code)).toEqual(['A-1', 'A-3'])
  })

  it('все элементы canceled — параметр поддержан (T4 слита), список как есть', () => {
    const raw = [card('A-1', 'canceled'), card('A-2', 'canceled')]
    expect(canceledOnly(raw)).toEqual(raw)
  })

  it('пустой ответ остаётся пустым (проект без отменённых)', () => {
    expect(canceledOnly([])).toEqual([])
  })

  it('единственный элемент не canceled — пусто, а не «сырой» список', () => {
    expect(canceledOnly([card('A-9', 'review')])).toEqual([])
  })
})
