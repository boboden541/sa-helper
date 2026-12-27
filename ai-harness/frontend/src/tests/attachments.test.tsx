// Vitest: блок «Вложения» карточки (СТ FNR-22 5.5): строки со своими и
// унаследованными вложениями, предупреждение «работа идёт по версии N»,
// ошибка проверки пути видна сразу, предупреждение про секреты в форме.

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import type { Attachment } from '../api/attachments'

const state = vi.hoisted(() => ({
  items: [] as unknown[],
  checkError: null as string | null,
  listError: null as string | null,
  patchError: null as string | null,
  added: [] as unknown[],
}))

vi.mock('../api/attachments', async (orig) => {
  const real = await orig<typeof import('../api/attachments')>()
  return {
    ...real,
    attachmentsApi: {
      list: async () => {
        if (state.listError) throw new Error(state.listError)
        return { items: state.items }
      },
      check: async () => {
        if (state.checkError) throw new Error(state.checkError)
        return { ok: true, path: '/x', isFolder: true, files: 3, sizeBytes: 10, readability: 'full', readabilityCounts: { full: 3, partial: 0, none: 0 } }
      },
      addDraft: async (_code: string, d: unknown) => { state.added.push(d); return d },
      files: async () => ({ files: [], derived: [] }),
      fileUrl: () => '/f',
      refresh: async () => ({}),
      patch: async () => {
        if (state.patchError) throw new Error(state.patchError)
        return {}
      },
      remove: async () => undefined,
    },
  }
})

import { AttachmentsBlock } from '../features/task-card/parts/AttachmentsBlock'

const att = (over: Partial<Attachment>): Attachment => ({
  name: 'prototype', description: 'Прототип, эталон вёрстки', sourceKind: 'path', sourcePath: '/Users/me/p',
  includeMask: null, isReference: true, readability: 'partial', readabilityCounts: { full: 2, partial: 1, none: 0 },
  isFolder: true, files: ['a.html', 'b.css', 'c.png'], derived: [], version: 3, versionAt: '2026-12-27T10:31:00',
  sizeBytes: 100, storedPath: '/store/v3', inheritedFrom: null, sourceAvailable: true, warning: null, ...over,
})

beforeEach(() => {
  cleanup()
  state.items = []
  state.checkError = null
  state.listError = null
  state.patchError = null
  state.added = []
})

describe('AttachmentsBlock (СТ FNR-22 5.5)', () => {
  it('own_and_inherited_rows: эталон, версия, читаемость; унаследованное — без правки', async () => {
    state.items = [
      att({}),
      att({ name: 'spec', description: 'ТЗ на редизайн', sourceKind: 'upload', isFolder: false, isReference: false,
        readability: 'full', files: ['spec.pdf'], inheritedFrom: 'AH-384', version: 1 }),
    ]
    const { container } = render(<AttachmentsBlock code="AH-400" />)
    expect(await screen.findByText('prototype')).toBeTruthy()
    const own = container.querySelector('[data-name="prototype"]')!
    expect(own.textContent).toContain('эталон')
    expect(own.textContent).toContain('путь · папка · v3')
    expect(own.textContent).toContain('частично')
    expect(own.textContent).toContain('Обновить сейчас')
    const inherited = container.querySelector('[data-name="spec"]')!
    expect(inherited.textContent).toContain('из истории AH-384')
    expect(inherited.textContent).toContain('агенты прочтут')
    expect(inherited.textContent).not.toContain('Изменить')
    expect(inherited.textContent).not.toContain('Убрать')
  })

  it('source_unavailable_warning: «работа идёт по версии N»', async () => {
    state.items = [att({ sourceAvailable: false, warning: 'источник недоступен — работа идёт по версии 3' })]
    render(<AttachmentsBlock code="AH-400" />)
    expect(await screen.findByText('источник недоступен — работа идёт по версии 3')).toBeTruthy()
  })

  it('path_error_shown_immediately: ошибка проверки пути видна до прикрепления, секреты — предупреждение', async () => {
    state.checkError = 'путь не виден конвейеру — загрузите файл'
    render(<AttachmentsBlock code="AH-400" />)
    fireEvent.click(await screen.findByText('＋ вложение'))
    expect(screen.getByText(/не прикладывайте секреты/)).toBeTruthy()
    fireEvent.change(screen.getByLabelText(/Имя/), { target: { value: 'outside' } })
    fireEvent.change(screen.getByLabelText(/Описание/), { target: { value: 'Материал вне корней' } })
    fireEvent.change(screen.getByLabelText(/Путь на устройстве/), { target: { value: '/opt/x' } })
    fireEvent.click(screen.getByText('Проверить'))
    expect((await screen.findByRole('alert')).textContent).toContain('путь не виден конвейеру — загрузите файл')
    fireEvent.click(screen.getByText('Прикрепить'))
    await vi.waitFor(() => expect(screen.getByRole('alert')).toBeTruthy())
    expect(state.added).toEqual([])
  })

  it('add_path_ok: проверка прошла — вложение прикрепляется', async () => {
    render(<AttachmentsBlock code="AH-400" />)
    fireEvent.click(await screen.findByText('＋ вложение'))
    fireEvent.change(screen.getByLabelText(/Имя/), { target: { value: 'prototype' } })
    fireEvent.change(screen.getByLabelText(/Описание/), { target: { value: 'Прототип, эталон вёрстки' } })
    fireEvent.change(screen.getByLabelText(/Путь на устройстве/), { target: { value: '/Users/me/p' } })
    fireEvent.click(screen.getByText('Прикрепить'))
    await vi.waitFor(() => expect(state.added.length).toBe(1))
    expect(state.added[0]).toMatchObject({ mode: 'path', name: 'prototype', sourcePath: '/Users/me/p' })
  })

  it('list_error_shown: сбой загрузки списка — ошибка, а не «Вложений нет»', async () => {
    state.listError = 'HTTP 500'
    render(<AttachmentsBlock code="AH-400" />)
    expect((await screen.findByRole('alert')).textContent).toContain('Список вложений не загрузился: HTTP 500')
    expect(screen.queryByText(/Вложений нет/)).toBeNull()
  })

  it('form_validates_name_and_description: имя и описание проверяются до отправки', async () => {
    render(<AttachmentsBlock code="AH-400" />)
    fireEvent.click(await screen.findByText('＋ вложение'))
    fireEvent.change(screen.getByLabelText(/Имя/), { target: { value: 'плохое имя' } })
    fireEvent.change(screen.getByLabelText(/Описание/), { target: { value: 'Достаточно длинное описание' } })
    fireEvent.change(screen.getByLabelText(/Путь на устройстве/), { target: { value: '/Users/me/p' } })
    fireEvent.click(screen.getByText('Прикрепить'))
    expect((await screen.findByRole('alert')).textContent).toContain('латиница, цифры и дефис')
    fireEvent.change(screen.getByLabelText(/Имя/), { target: { value: 'ok-name' } })
    fireEvent.change(screen.getByLabelText(/Описание/), { target: { value: 'коротко' } })
    fireEvent.click(screen.getByText('Прикрепить'))
    expect((await screen.findByRole('alert')).textContent).toContain('не короче 10 символов')
    expect(state.added).toEqual([])
  })

  it('edit_closes_after_success_only: ошибка сохранения оставляет форму открытой', async () => {
    state.items = [att({})]
    state.patchError = 'имя занято в истории'
    render(<AttachmentsBlock code="AH-400" />)
    fireEvent.click(await screen.findByText('Изменить'))
    fireEvent.click(screen.getByText('Сохранить'))
    expect((await screen.findByRole('alert')).textContent).toContain('имя занято в истории')
    expect(screen.getByLabelText('Описание вложения')).toBeTruthy()
    state.patchError = null
    fireEvent.click(screen.getByText('Сохранить'))
    await vi.waitFor(() => expect(screen.queryByLabelText('Описание вложения')).toBeNull())
  })
})
