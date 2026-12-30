// Vitest: «Ждёт вас» (0040) — решение по остановке с вариантами и рекомендацией,
// свой ответ, «Снять блокировку», «Перевести вручную…»; блок «ждёт связанную
// задачу» без кнопок решения; пилюля «Ждут вас» в шапке; ручная блокировка
// требует минимум двух вариантов.

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'

const { answerQuestion, resumeTask, waiting, transition } = vi.hoisted(() => ({
  answerQuestion: vi.fn(async () => ({ ok: true, resumed: true, status: 'in_testing' })),
  resumeTask: vi.fn(async () => ({ applied: true, status: 'in_progress' })),
  waiting: vi.fn(async () => ({
    items: [
      { code: 'AH-7', title: 'Диалог создания', kind: 'decision', line: 'Вливание снова остановлено', since: '2026-12-30T10:00:00Z' },
      { code: 'AH-8', title: 'Доска', kind: 'question', line: 'Какой порог?', since: '2026-12-30T10:05:00Z' },
    ],
  })),
  transition: vi.fn(async () => ({ applied: true })),
}))

vi.mock('../api/client', () => ({ api: { answerQuestion, resumeTask, waiting, transition } }))

import type { TaskCard } from '../api/client'
import { WaitingBlock, decisionDetails } from '../features/task-card/parts/WaitingBlock'
import { WaitingPill } from '../features/waiting/WaitingPill'
import { TransBlock, blockChoices } from '../features/task-card/parts/TransBlock'

const L = (k: string) => ({ in_testing: 'На тестировании', in_progress: 'В работе', blocked: 'Заблокировано' }[k] ?? k)

const decision = {
  id: 'd1', kind: 'decision',
  question: '**Что случилось.** Вливание снова остановлено.\n\n**Как выбрать.** Если удалённое — старая версия, выберите первый.',
  choices: ['Задача заменяет эту работу', 'Вернуть удалённое'],
  options: [
    { label: 'Задача заменяет эту работу', effect: 'В постановку добавится строка «Заменяет работу»' },
    { label: 'Вернуть удалённое', effect: 'Разработчик восстановит работу соседей' },
  ],
  recommended: 1,
  status: 'open', answer: null, allow: null, always: null, createdAt: '2026-12-30T10:00:00Z',
}

function card(extra: Partial<TaskCard> = {}): TaskCard {
  return {
    code: 'AH-7', title: 'Т', priority: 'medium', type: 'common_task', statusKey: 'blocked',
    blockedReason: 'Вливание снова остановлено.', blockedRule: 'MERGE_GUARD', blockedFrom: 'in_testing',
    questions: [decision], ...extra,
  }
}

beforeEach(() => {
  cleanup()
  answerQuestion.mockClear()
  resumeTask.mockClear()
  transition.mockClear()
})

describe('WaitingBlock: решение по остановке', () => {
  it('варианты с последствиями, рекомендованный отмечен, клик отправляет номер варианта', async () => {
    const reload = vi.fn()
    render(<WaitingBlock code="AH-7" card={card()} L={L} reload={reload} onManual={() => {}} />)
    expect(screen.getByText('Ждёт вашего решения')).toBeTruthy()
    expect(screen.getByText('остановлена на этапе «На тестировании»')).toBeTruthy()
    expect(screen.getByText('Разработчик восстановит работу соседей')).toBeTruthy()
    const rec = screen.getByText('рекомендую').closest('button')
    expect(rec?.textContent).toContain('Вернуть удалённое')
    fireEvent.click(screen.getByRole('button', { name: /Задача заменяет эту работу/ }))
    await waitFor(() => expect(answerQuestion).toHaveBeenCalledWith('AH-7', 'd1', { answer: '', choice: 0 }))
    expect(reload).toHaveBeenCalled()
  })

  it('свой ответ уходит без номера варианта', async () => {
    render(<WaitingBlock code="AH-7" card={card()} L={L} reload={() => {}} onManual={() => {}} />)
    fireEvent.change(screen.getByLabelText('Комментарий к решению'), { target: { value: 'Сделай по прототипу' } })
    fireEvent.click(screen.getByRole('button', { name: 'Ответить своими словами' }))
    await waitFor(() => expect(answerQuestion).toHaveBeenCalledWith('AH-7', 'd1', { answer: 'Сделай по прототипу' }))
  })

  it('«Снять блокировку» и «Перевести вручную…» доступны у блока', async () => {
    const onManual = vi.fn()
    render(<WaitingBlock code="AH-7" card={card({ questions: [] })} L={L} reload={() => {}} onManual={onManual} />)
    expect(screen.getByText('Работа остановлена — нужна ваша помощь')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: 'Снять блокировку' }))
    await waitFor(() => expect(resumeTask).toHaveBeenCalledWith('AH-7', ''))
    fireEvent.click(screen.getByRole('button', { name: 'Перевести вручную…' }))
    expect(onManual).toHaveBeenCalled()
  })

  it('ждёт связанную задачу — без вариантов решения, с пояснением', () => {
    render(<WaitingBlock code="AH-7" card={card({ blockedRule: 'LINKS', questions: [] })} L={L}
      reload={() => {}} onManual={() => {}} />)
    expect(screen.getByText('Ждёт связанную задачу')).toBeTruthy()
    expect(screen.getByText(/Вернётся в работу сама/)).toBeTruthy()
    expect(screen.queryByRole('group', { name: 'Варианты решения' })).toBeNull()
  })

  it('незаблокированная задача без решения — блока нет', () => {
    const { container } = render(<WaitingBlock code="AH-7" card={card({ statusKey: 'in_progress', questions: [] })}
      L={L} reload={() => {}} onManual={() => {}} />)
    expect(container.textContent).toBe('')
  })

  it('причина не дублируется в тексте решения', () => {
    expect(decisionDetails(decision.question, 'Вливание снова остановлено.'))
      .toBe('**Как выбрать.** Если удалённое — старая версия, выберите первый.')
    expect(decisionDetails('Нужно решить, какой порт', 'Нужно решить, какой порт')).toBe('')
  })
})

describe('WaitingPill: «Ждут вас» в шапке', () => {
  it('счётчик и меню; пункт открывает карточку', async () => {
    const navigate = vi.fn()
    render(<WaitingPill navigate={navigate} />)
    const pill = await screen.findByRole('button', { name: /Ждут вас/ })
    expect(pill.textContent).toContain('2')
    fireEvent.click(pill)
    expect(screen.getByText('нужно решение')).toBeTruthy()
    fireEvent.click(screen.getByRole('menuitem', { name: /AH-8/ }))
    expect(navigate).toHaveBeenCalledWith('#AH-8')
  })
})

describe('Ручная блокировка — вопрос с вариантами', () => {
  it('разбор вариантов и рекомендации', () => {
    expect(blockChoices('А\n\n Б \n', '2')).toEqual({ choices: ['А', 'Б'], recommended: 2 })
    expect(blockChoices('А', '3')).toEqual({ choices: ['А'], recommended: null })
  })

  it('«Заблокировано» открывает форму; без двух вариантов кнопка недоступна', async () => {
    const c = card({ statusKey: 'in_progress', questions: [], gate: { allowed: ['blocked'], denied: [] } })
    render(<TransBlock code="AH-7" card={c} L={L} reload={() => {}} />)
    fireEvent.click(screen.getByRole('button', { name: 'Заблокировано' }))
    expect(transition).not.toHaveBeenCalled()
    const submit = screen.getByRole('button', { name: 'Заблокировать' }) as HTMLButtonElement
    fireEvent.change(screen.getByPlaceholderText('Что случилось и что нужно решить (обязательно)…'),
      { target: { value: 'Нужно решить, какой порт' } })
    fireEvent.change(screen.getByLabelText('Варианты решения'), { target: { value: '8080' } })
    expect(submit.disabled).toBe(true)
    fireEvent.change(screen.getByLabelText('Варианты решения'), { target: { value: '8080\n8088' } })
    expect(submit.disabled).toBe(false)
    fireEvent.click(submit)
    await waitFor(() => expect(transition).toHaveBeenCalledWith('AH-7', 'blocked', 'Нужно решить, какой порт', {
      choices: ['8080', '8088'], recommended: null, question: 'Нужно решить, какой порт',
    }))
  })
})
