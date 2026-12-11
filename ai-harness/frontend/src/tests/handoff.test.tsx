// Vitest: блок «Передача работы» (HandoffBlock) — СТ FNR_17 §5.3.1.
// AC-5.3.1.1 две версии: последняя раскрыта, прежние свёрнуты; AC-5.3.1.2/5
// документов нет — блока нет; AC-5.3.1.3 пометка демона — часть текста;
// AC-5.3.1.4 закрытие прогона → перечитывание; AC-5.3.1.6 20000 знаков.

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, render, screen } from '@testing-library/react'

// jsdom без EventSource — блок сам поток не создаёт, но stub по образцу
// runlog.test.tsx:14 (паттерн тестов блока карточки).
vi.stubGlobal('EventSource', class {})

// Состояние мока handoff-версий: компонент ходит только в api.artifact(code, 'handoff')
const handoff = vi.hoisted(() => ({
  versions: [] as { version: number; bodyMd: string; at: string }[],
  calls: 0,
}))

vi.mock('../api/client', () => ({
  api: {
    artifact: async () => {
      handoff.calls += 1
      return { versions: handoff.versions }
    },
  },
}))

import { HandoffBlock } from '../features/task-card/parts/HandoffBlock'
import { type LiveRun } from '../features/task-card/parts/common'

const v = (n: number, bodyMd: string) => ({
  version: n, bodyMd, at: `2026-12-11T0${n}:30:45`,
})

const RUN: LiveRun = { agent: 'Разработчик', minutes: 3, total: 1200, stale: false }
const DAEMON_BODY =
  '# Документ передачи — AH-296\n\n> **Составлен демоном** — агент не оставил документ передачи; факты прогона.\n\n## Время работы'

beforeEach(() => {
  cleanup()
  handoff.versions = []
  handoff.calls = 0
})

describe('HandoffBlock: блок «Передача работы» (СТ FNR_17 §5.3.1)', () => {
  it('two_versions_latest_open_previous_collapsed: бейдж v2, последняя раскрыта, первая свёрнута, у каждой время', async () => {
    handoff.versions = [v(1, 'текст первой версии'), v(2, DAEMON_BODY)]
    const { container } = render(<HandoffBlock code="AH-296" liveRun={null} />)

    expect(await screen.findByText('Передача работы')).toBeTruthy()
    // бейдж последней версии в шапке блока (по образцу ArtifactBlock .progr)
    expect(container.querySelector('.blk-h .progr')?.textContent).toBe('v2')
    const details = container.querySelectorAll('details.tech')
    expect(details.length).toBe(2)
    // jsdom не сворачивает <details> — «раскрыта/свёрнута» проверяем атрибутом open
    expect(details[0].hasAttribute('open')).toBe(false)
    expect(details[1].hasAttribute('open')).toBe(true)
    // время создания каждой версии в summary — формат ArtifactBlock
    expect(details[0].querySelector('summary')?.textContent).toContain('Версия v1 · 2026-12-11 01:30')
    expect(details[1].querySelector('summary')?.textContent).toContain('Версия v2 · 2026-12-11 02:30')
  })

  it('no_documents_no_block: документов нет — блока нет (ручной перехват handoff не пишет, AC-5.3.1.5)', async () => {
    handoff.versions = []
    const { container } = render(<HandoffBlock code="AH-296" liveRun={null} />)
    // дождаться ответа GET: пусто и ПОСЛЕ загрузки, а не только до неё
    await vi.waitFor(() => expect(handoff.calls).toBe(1))
    expect(container.querySelector('.blk')).toBeNull()
    expect(container.querySelector('details')).toBeNull()
  })

  it('daemon_header_shown_as_text: пометка «Составлен демоном» — часть текста документа, без обработки', async () => {
    handoff.versions = [v(1, DAEMON_BODY)]
    const { container } = render(<HandoffBlock code="AH-296" liveRun={null} />)
    await screen.findByText(/Составлен демоном/)
    // тело рендерится как есть в <pre>: markdown-разметка видна литерально
    const pre = container.querySelector('details.tech pre')
    expect(pre?.textContent).toContain('> **Составлен демоном** — агент не оставил документ передачи; факты прогона.')
  })

  it('live_run_finish_triggers_reload: прогон был → прогона нет — версии перечитаны, блок появился', async () => {
    handoff.versions = []
    const { rerender } = render(<HandoffBlock code="AH-296" liveRun={RUN} />)
    await vi.waitFor(() => expect(handoff.calls).toBe(1))
    // при старте документов ещё не было
    expect(document.querySelector('.blk')).toBeNull()
    // прогон закрылся, демон успел записать документ v1 (сигнал SSE карточки)
    handoff.versions = [v(1, DAEMON_BODY)]
    rerender(<HandoffBlock code="AH-296" liveRun={null} />)
    expect(await screen.findByText('Передача работы')).toBeTruthy()
    expect(handoff.calls).toBe(2)
  })

  it('max_length_20000_renders: документ предельной длины рендерится целиком', async () => {
    const mark = '\n\n> …обрезано до 20000 знаков при сохранении записи; полный текст — в файле документа'
    const body = 'х'.repeat(20000 - mark.length) + mark
    expect(body.length).toBe(20000)
    handoff.versions = [v(1, body)]
    const { container } = render(<HandoffBlock code="AH-296" liveRun={null} />)
    await screen.findByText(/обрезано до 20000/)
    const pre = container.querySelector('details.tech pre')
    expect(pre?.textContent?.length).toBe(20000)
    expect(pre?.textContent?.endsWith('полный текст — в файле документа')).toBe(true)
  })
})
