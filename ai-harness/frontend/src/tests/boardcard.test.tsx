// Vitest: карточка с данными из реестра статусов — чип этапа с «нестандартной»
// подписью и цветом. Прежняя разметка (без новых props) закреплена tests/taskcard.test.tsx.

import { describe, expect, it } from 'vitest'
import { renderToStaticMarkup } from 'react-dom/server'
import type { TaskCard } from '../api/client'
import { TaskCardView } from '../features/board/TaskCard'

const base: TaskCard = {
  code: 'AH-1', title: 'Т', priority: 'medium', type: 'analyse_task', statusKey: 'debate',
}
const noop = () => {}

describe('card with registry data', () => {
  it('chip shows the registry label of a custom status and the card takes the given color', () => {
    const html = renderToStaticMarkup(
      <TaskCardView task={base} merged onOpen={noop} onOpenPage={noop}
        statusLabel="Дебаты" statusColor="#123456" />,
    )
    expect(html).toContain('>Дебаты<')
    expect(html).toContain('--st:#123456')
  })

  it('without registry data the markup falls back to the built-in dictionaries', () => {
    const html = renderToStaticMarkup(
      <TaskCardView task={base} merged={false} onOpen={noop} onOpenPage={noop} />,
    )
    expect(html).toContain('--st:#8792a3')
    expect(html).not.toContain('st-chip')
  })
})
