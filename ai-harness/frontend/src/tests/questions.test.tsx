// Vitest: блок вопросов агента (0021) — открытый вопрос с вариантами, ответ
// уходит в API; согласие на команду понимает «Разрешить всегда»; блок
// проверок показывает блокирующие проверки и битые ссылки.

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'

// vi.mock поднимается выше импортов — моки объявляем через vi.hoisted
const { answerQuestion, resolveUnknown, forgetAllowedCommand } = vi.hoisted(() => ({
  answerQuestion: vi.fn(async () => ({ ok: true })),
  resolveUnknown: vi.fn(async () => ({ ok: true })),
  forgetAllowedCommand: vi.fn(async () => ({ ok: true, removed: true })),
}))

vi.mock('../api/client', () => ({
  api: { answerQuestion, resolveUnknown, forgetAllowedCommand },
}))

import { ChecksBlock } from '../features/task-card/parts/ChecksBlock'
import { QuestionsBlock, consentOf } from '../features/task-card/parts/QuestionsBlock'

beforeEach(() => {
  cleanup()
  answerQuestion.mockClear()
  resolveUnknown.mockClear()
})

const openQuestion = {
  id: 'q1', kind: 'question', question: 'Какой порт: 8080 или 8088?', choices: ['8080', '8088'],
  status: 'open', answer: null, allow: null, always: null, createdAt: '2026-12-03T10:00:00+00:00',
}
const commandQuestion = {
  id: 'q2', kind: 'command', question: 'Агент запрашивает разрешение выполнить команду:\ngit push origin main',
  choices: ['Разрешить', 'Разрешить всегда (эта команда)', 'Запретить'],
  status: 'open', answer: null, allow: null, always: null, createdAt: '2026-12-03T10:00:00+00:00',
}

describe('QuestionsBlock: вопрос агента виден и отвечаем', () => {
  it('открытый вопрос — кнопки вариантов, клик отправляет ответ', async () => {
    const reload = vi.fn()
    render(<QuestionsBlock code="AH-1" questions={[openQuestion]} allowedCommands={[]} reload={reload} />)
    expect(await screen.findByText('Агент ждёт ответа человека')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: '8080' }))
    await waitFor(() => expect(answerQuestion).toHaveBeenCalledWith('AH-1', 'q1', { answer: '8080' }))
    expect(reload).toHaveBeenCalled()
  })

  it('команда: «Разрешить всегда» уходит с always=true, «Запретить» — с allow=false', async () => {
    render(<QuestionsBlock code="AH-1" questions={[commandQuestion]} allowedCommands={[]} reload={() => {}} />)
    expect(await screen.findByText('Агент запрашивает разрешение на команду')).toBeTruthy()
    expect(screen.getByText(/git push origin main/)).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: 'Разрешить всегда (эта команда)' }))
    await waitFor(() =>
      expect(answerQuestion).toHaveBeenCalledWith('AH-1', 'q2', {
        answer: 'Разрешить всегда (эта команда)', allow: true, always: true,
      }),
    )
    fireEvent.click(screen.getByRole('button', { name: 'Запретить' }))
    await waitFor(() =>
      expect(answerQuestion).toHaveBeenLastCalledWith('AH-1', 'q2', {
        answer: 'Запретить', allow: false, always: false,
      }),
    )
  })

  it('свободный ответ: Enter в поле отправляет текст', async () => {
    render(<QuestionsBlock code="AH-1" questions={[openQuestion]} allowedCommands={[]} reload={() => {}} />)
    await screen.findByText('Агент ждёт ответа человека')
    const input = screen.getByPlaceholderText('Свой ответ…') as HTMLInputElement
    fireEvent.change(input, { target: { value: '8088, но через env' } })
    fireEvent.keyDown(input, { key: 'Enter' })
    await waitFor(() => expect(answerQuestion).toHaveBeenCalledWith('AH-1', 'q1', { answer: '8088, но через env' }))
  })

  it('без вопросов и разрешений блок не рендерится; история и «всегда разрешённые» — рендерятся', () => {
    const { container } = render(<QuestionsBlock code="AH-1" questions={[]} allowedCommands={[]} reload={() => {}} />)
    expect(container.innerHTML).toBe('')
    const answered = { ...openQuestion, status: 'answered', answer: '8080', answeredBy: 'Алексей' }
    render(<QuestionsBlock code="AH-1" questions={[answered]} allowedCommands={['pytest -q']} reload={() => {}} />)
    expect(screen.getByText(/ответил: 8080/)).toBeTruthy()
    expect(screen.getByText('Алексей')).toBeTruthy()
    expect(screen.getByText('pytest -q')).toBeTruthy()
    fireEvent.click(screen.getByTitle('Больше не разрешать автоматически'))
    expect(forgetAllowedCommand).toHaveBeenCalledWith('AH-1', 'pytest -q')
  })

  it('consentOf разбирает варианты согласия', () => {
    expect(consentOf('Разрешить')).toEqual({ allow: true, always: false })
    expect(consentOf('Разрешить всегда (эта команда)')).toEqual({ allow: true, always: true })
    expect(consentOf('Запретить')).toEqual({ allow: false, always: false })
  })

  it('истёкший вопрос — метка «истёк без ответа» и счётчик истёкших в заголовке блока', () => {
    const expired = {
      id: 'q3', kind: 'command', question: 'DELETE тестового проекта PSIL с отметкой связей',
      choices: ['Разрешить', 'Разрешить всегда (эта команда)', 'Запретить'],
      status: 'expired', answer: null, allow: null, always: null,
      createdAt: '2026-12-17T08:33:00+00:00',
    }
    render(<QuestionsBlock code="AH-278" questions={[expired]} allowedCommands={[]} reload={() => {}} />)
    expect(screen.getByText('истёк без ответа')).toBeTruthy()
    expect(screen.getByText('истёкших: 1')).toBeTruthy()
    expect(screen.getByText(/Без ответа — истекло окно ожидания/)).toBeTruthy()
    // свежие сверху: единственный вопрос в истории — самый новый
    expect(screen.getByText(/DELETE тестового проекта PSIL/)).toBeTruthy()
  })
})

describe('ChecksBlock: проверки, доказательства, неизвестности', () => {
  it('показывает блокирующее число, проверки, битые ссылки; закрытие неизвестности уходит в API', async () => {
    const reload = vi.fn()
    render(
      <ChecksBlock code="AH-1" reload={reload}
        checks={[{ id: 'c1', batchId: 'b', origin: 'daemon', check: 'build', title: 'Сборка', passed: false,
          unknowns: [], claims: [], detail: 'exit 2\nerror: expected `;`', durationMs: 1200, createdAt: '' }]}
        claims={[{ id: 'k1', text: 'Функция в модуле', confidence: 'observed', status: 'mismatch',
          evidence: ['mod.py:77'], verification: [{ ref: 'mod.py:77', ok: false, detail: 'строка 77 вне файла (всего 3)' }],
          createdAt: '' }]}
        unknowns={[{ id: 'u1', question: 'Куда пишет cron?', severity: 'high', status: 'open', probes: [],
          evidenceFor: [], evidenceAgainst: [], resolution: null, createdAt: '' }]} />,
    )
    expect(await screen.findByText(/блокирует: 3/)).toBeTruthy()
    expect(screen.getByText('Сборка')).toBeTruthy()
    expect(screen.getByText(/mod.py:77 — строка 77 вне файла/)).toBeTruthy()
    expect(screen.getByText('Куда пишет cron?')).toBeTruthy()
    const input = screen.getByPlaceholderText('Чем закрыть (ответ/решение)') as HTMLInputElement
    fireEvent.change(input, { target: { value: 'cron не используется' } })
    fireEvent.click(screen.getByRole('button', { name: 'Закрыть' }))
    await waitFor(() => expect(resolveUnknown).toHaveBeenCalledWith('AH-1', 'u1', 'cron не используется'))
    expect(reload).toHaveBeenCalled()
  })

  it('пустые данные — блок не рендерится', () => {
    const { container } = render(<ChecksBlock code="AH-1" checks={[]} claims={[]} unknowns={[]} reload={() => {}} />)
    expect(container.innerHTML).toBe('')
  })
})
