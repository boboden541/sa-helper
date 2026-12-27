// Vitest: охват файлов в шапке карточки (FNR-22 4.6.2 п.1) — показ, правка
// шаблонов по одному в строке, у истории подпись «Зона».

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'

const calls = vi.hoisted(() => ({ patch: [] as unknown[] }))

vi.mock('../api/client', () => ({
  api: {
    patchTask: async (code: string, payload: unknown) => {
      calls.patch.push([code, payload])
      return {}
    },
  },
}))
vi.mock('../shared/toast', () => ({ toast: () => undefined }))

import { FileScopeItem } from '../features/task-card/parts/FileScope'

beforeEach(() => {
  cleanup()
  calls.patch = []
})

describe('FileScopeItem', () => {
  it('без охвата — «не объявлен», у истории подпись «Зона»', () => {
    render(<FileScopeItem code="AH-1" type="story" scope={null} reload={() => undefined} />)
    expect(screen.getByText('Зона')).toBeTruthy()
    expect(screen.getByTestId('file-scope').textContent).toBe('не объявлен')
  })

  it('показывает первый шаблон и счётчик остальных', () => {
    render(<FileScopeItem code="AH-2" type="common_task" scope={['a/**', 'b.css']} reload={() => undefined} />)
    expect(screen.getByText('Охват')).toBeTruthy()
    expect(screen.getByTestId('file-scope').textContent).toBe('a/** +1')
  })

  it('правка сохраняет шаблоны по строкам и перечитывает карточку', async () => {
    const reload = vi.fn()
    render(<FileScopeItem code="AH-3" type="common_task" scope={['a/**']} reload={reload} />)
    fireEvent.click(screen.getByTitle('Изменить: охват'))
    const area = screen.getByLabelText(/шаблоны путей/) as HTMLTextAreaElement
    expect(area.value).toBe('a/**')
    fireEvent.change(area, { target: { value: 'a/**\n\n  frontend/src/x.css  ' } })
    fireEvent.click(screen.getByText('Сохранить'))
    await waitFor(() => expect(reload).toHaveBeenCalled())
    expect(calls.patch).toEqual([['AH-3', { fileScope: ['a/**', 'frontend/src/x.css'] }]])
  })
})
