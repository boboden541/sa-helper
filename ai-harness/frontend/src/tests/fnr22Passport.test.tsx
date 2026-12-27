// FNR-22 UI 5.3 (паспорт проверки проекта в «Проектах») и 5.4 (остановленное
// вливание в блоке «Сейчас» карточки).

import { afterEach, describe, expect, it } from 'vitest'
import { cleanup, render, screen } from '@testing-library/react'
import { PassportLine } from '../features/settings/tabs/PassportLine'
import { TransBlock } from '../features/task-card/parts/TransBlock'
import type { TaskCard } from '../api/client'

afterEach(cleanup)

describe('Паспорт проверки проекта (UI 5.3)', () => {
  it('заполненный — что описано: подъём стенда, вход, данные', () => {
    render(<PassportLine passport={{ state: 'filled', start: 'bash scripts/sandbox.sh stand up {code}', auth: 'form', seed: null }} />)
    const line = screen.getByTestId('passport-line')
    expect(line.textContent).toContain('паспорт заполнен')
    expect(line.textContent).toContain('sandbox.sh stand up')
    expect(line.textContent).toContain('форма входа')
    expect(line.textContent).toContain('без загрузки')
  })

  it('не заполненный — пояснение про неизвестность', () => {
    render(<PassportLine passport={{ state: 'missing' }} />)
    expect(screen.getByTestId('passport-line').textContent).toMatch(/не заполнен.*«неизвестность»/)
  })

  it('ошибка чтения — причина', () => {
    render(<PassportLine passport={{ state: 'error', reason: 'секрет в паспорте: auth.password' }} />)
    const line = screen.getByTestId('passport-line')
    expect(line.textContent).toContain('ошибка чтения')
    expect(line.textContent).toContain('секрет в паспорте')
  })

  it('пока состояние не пришло — строки нет', () => {
    const { container } = render(<PassportLine />)
    expect(container.textContent).toBe('')
  })
})

describe('Остановленное вливание (UI 5.4)', () => {
  const card = (stoppedMerge: string | null): TaskCard => ({
    code: 'AH-1', title: 'Т', priority: 'medium', type: 'common_task', statusKey: 'in_progress',
    gate: { allowed: [], denied: [] }, stoppedMerge,
  })

  it('фраза и перечень под «Сейчас»', () => {
    render(<TransBlock code="AH-1" L={(k) => k} reload={() => {}}
      card={card('Вливание остановлено: ломает проверки истории — 1 (пачка check:abcd1234).\nУпали:\n- Карточка задачи')} />)
    const block = screen.getByTestId('stopped-merge')
    expect(block.textContent).toContain('Вливание остановлено: ломает проверки истории')
    expect(block.textContent).toContain('- Карточка задачи')
  })

  it('без остановки — блока нет', () => {
    render(<TransBlock code="AH-1" L={(k) => k} reload={() => {}} card={card(null)} />)
    expect(screen.queryByTestId('stopped-merge')).toBeNull()
  })
})
