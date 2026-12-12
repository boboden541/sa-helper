// Vitest: кнопка конвейера (AH-293, СТ FNR_17 §5.1.1) — машина состояний с
// приоритетом §8.1, метка пауз проектов, обновление (live ≤1 c + опрос 60 c +
// мгновенно из ответа паузы), тексты подтверждений с N и M, строка демона,
// reduced-motion и доступность. Паттерн — questions.test.tsx (vi.mock клиента).

/// <reference types="node" />
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import type { PipelineStatus } from '../api/client'

// vi.mock поднимается выше импортов — моки объявляем через vi.hoisted
const { pipelineStatus, pipelinePause, live } = vi.hoisted(() => ({
  pipelineStatus: vi.fn(),
  pipelinePause: vi.fn(),
  live: { listener: null as null | (() => void) },
}))

vi.mock('../api/client', () => ({
  api: { pipelineStatus, pipelinePause },
}))
// настоящий subscribeLive открывает EventSource — в jsdom его нет
vi.mock('../shared/live', () => ({
  subscribeLive: (fn: () => void) => {
    live.listener = fn
    return () => { live.listener = null }
  },
  currentLive: () => ({}),
}))

import { PipelineButton } from '../features/pipeline/PipelineButton'
import {
  daemonLineKey, graceMinutes, pauseConfirmText, pausedProjectsLabel, pausedProjectsShort,
  pipelineStateKey, resumeConfirmText,
} from '../features/pipeline/model'
import { usePipeline } from '../features/pipeline/usePipeline'
import { currentToasts } from '../shared/toast'

const STATUS = (over: Partial<PipelineStatus> = {}): PipelineStatus => ({
  paused: false, daemonAlive: true, activeRuns: 2, stoppingRuns: 0,
  pausedProjects: 0, stopGraceSeconds: 180, warnings: [], projects: [], ...over,
})

// каркас как в App: хук машины состояний + презентационная кнопка
function Harness() {
  const p = usePipeline('board')
  return (
    <PipelineButton stateKey={p.stateKey}
      activeRuns={p.status?.activeRuns ?? 0}
      pausedProjects={p.status?.pausedProjects ?? 0}
      onToggle={p.toggle} />
  )
}

const button = () => document.querySelector('.pipeline-btn') as HTMLElement
const dot = () => document.querySelector('.pipeline-btn .dot') as HTMLElement

beforeEach(() => {
  cleanup()
  pipelineStatus.mockReset()
  pipelinePause.mockReset()
  // дефолт: клик по кнопке в тестах подтверждений получает успешный ответ
  pipelinePause.mockResolvedValue({ ok: true, paused: false, stopRequested: 0 })
  live.listener = null
})
afterEach(() => {
  cleanup()
  vi.useRealTimers()
})

describe('машина состояний — приоритет СТ §8.1 (AC-5.1.1.1–4, 6)', () => {
  it('test_ac_5_1_1_1_running: анимация, число 2, подпись «весь конвейер»', async () => {
    pipelineStatus.mockResolvedValue(STATUS())
    render(<Harness />)
    expect(await screen.findByText('работает')).toBeTruthy()
    expect(button().getAttribute('data-state')).toBe('running')
    expect(dot().className).toContain('pulse')
    expect(document.querySelector('.pl-runs')?.textContent).toBe('2')
    expect(button().textContent).toContain('весь конвейер')
  })

  it('test_ac_5_1_1_2_paused: статичный «пауза» без анимации', async () => {
    pipelineStatus.mockResolvedValue(STATUS({ paused: true }))
    render(<Harness />)
    expect(await screen.findByText('пауза')).toBeTruthy()
    expect(button().getAttribute('data-state')).toBe('paused')
    expect(dot().className).not.toContain('pulse')
    expect(dot().className).not.toContain('calm')
    // число активных прогонов в «пауза» показывается (утверждённый макет, §5.1.1.2.1)
    expect(document.querySelector('.pl-runs')?.textContent).toBe('2')
  })

  it('test_ac_5_1_1_3_daemon_down: серый «демон не отвечает», без числа', async () => {
    pipelineStatus.mockResolvedValue(STATUS({ daemonAlive: false }))
    render(<Harness />)
    expect(await screen.findByText('демон не отвечает')).toBeTruthy()
    expect(button().getAttribute('data-state')).toBe('daemon-down')
    expect(document.querySelector('.pl-runs')).toBeNull()
    expect(dot().className).not.toContain('pulse')
  })

  it('test_ac_5_1_1_4_stopping: янтарный «останавливаем» с числом', async () => {
    pipelineStatus.mockResolvedValue(STATUS({ stoppingRuns: 1 }))
    render(<Harness />)
    expect(await screen.findByText('останавливаем')).toBeTruthy()
    expect(button().getAttribute('data-state')).toBe('stopping')
    expect(document.querySelector('.pl-runs')?.textContent).toBe('2')
  })

  it('test_ac_5_1_1_6_priority: пауза важнее «демон не отвечает»', async () => {
    expect(pipelineStateKey('ready', STATUS({ paused: true, daemonAlive: false }))).toBe('paused')
    pipelineStatus.mockResolvedValue(STATUS({ paused: true, daemonAlive: false }))
    render(<Harness />)
    await screen.findByText('пауза')
    expect(button().getAttribute('data-state')).toBe('paused')
  })

  it('загрузка: тире вместо подписи, кнопка неактивна (СТ §5.1.1.2.1)', () => {
    pipelineStatus.mockReturnValue(new Promise(() => { /* ответ не приходит */ }))
    render(<Harness />)
    expect(button().getAttribute('data-state')).toBe('loading')
    expect(button().textContent).toContain('—')
    expect((button() as HTMLButtonElement).disabled).toBe(true)
  })

  it('ноль прогонов: «0» и спокойная анимация (СТ §5.1.1.2.6)', async () => {
    pipelineStatus.mockResolvedValue(STATUS({ activeRuns: 0 }))
    render(<Harness />)
    expect(await screen.findByText('работает')).toBeTruthy()
    expect(document.querySelector('.pl-runs')?.textContent).toBe('0')
    expect(dot().className).toContain('calm')
  })
})

describe('«нет связи» (AC-5.1.1.9)', () => {
  it('ошибка запроса: серый статичный, без числа и метки, кнопка неактивна', async () => {
    pipelineStatus.mockRejectedValue(new Error('boom'))
    render(<Harness />)
    expect(await screen.findByText('нет связи')).toBeTruthy()
    expect(button().getAttribute('data-state')).toBe('offline')
    expect((button() as HTMLButtonElement).disabled).toBe(true)
    expect(document.querySelector('.pl-runs')).toBeNull()
    expect(document.querySelector('.pipeline-pp')).toBeNull()
  })

  it('test_ac_5_1_1_9_rule10_after_success: успех с меткой → ошибка прячет число и метку', async () => {
    // правило 10 действует и при ошибке ПОСЛЕ успешного ответа: stale-число
    // и stale-метка при «нет связи» недостоверны (BF-1 ревью 12.12.2026)
    pipelineStatus.mockResolvedValueOnce(STATUS({ activeRuns: 1, pausedProjects: 2 }))
    pipelineStatus.mockRejectedValue(new Error('boom'))
    render(<Harness />)
    // успешный ответ: «работает» с числом и меткой «пауза в 2 проектах»
    expect(await screen.findByText('пауза в 2 проектах')).toBeTruthy()
    expect(document.querySelector('.pl-runs')?.textContent).toBe('1')
    // ошибка следующего запроса: «нет связи», число и метка не показываются
    await act(async () => {
      live.listener?.()
      await new Promise((r) => setTimeout(r, 950)) // дебаунс ≤1 c
    })
    expect(await screen.findByText('нет связи')).toBeTruthy()
    expect(button().getAttribute('data-state')).toBe('offline')
    expect((button() as HTMLButtonElement).disabled).toBe(true)
    expect(document.querySelector('.pl-runs')).toBeNull()
    expect(document.querySelector('.pipeline-pp')).toBeNull()
  })

  it('после ошибки следующий запрос идёт по общему правилу (правило 10)', async () => {
    pipelineStatus.mockRejectedValueOnce(new Error('boom'))
    pipelineStatus.mockResolvedValue(STATUS())
    render(<Harness />)
    await screen.findByText('нет связи')
    await act(async () => {
      live.listener?.()
      await new Promise((r) => setTimeout(r, 950)) // дебаунс ≤1 c
    })
    expect(await screen.findByText('работает')).toBeTruthy()
  })
})

describe('метка пауз проектов (AC-5.1.1.5)', () => {
  it('«пауза в 1 проекте» / «в N проектах», data-атрибут с N', () => {
    const { container, rerender } = render(
      <PipelineButton stateKey="running" activeRuns={1} pausedProjects={1} onToggle={() => {}} />)
    const pp = container.querySelector('.pipeline-pp') as HTMLElement
    expect(pp.getAttribute('data-paused-projects')).toBe('1')
    expect(pp.textContent).toContain('пауза в 1 проекте')
    rerender(<PipelineButton stateKey="running" activeRuns={1} pausedProjects={3} onToggle={() => {}} />)
    expect(container.querySelector('.pipeline-pp')?.textContent).toContain('пауза в 3 проектах')
    expect(container.querySelector('.pipeline-pp')?.getAttribute('data-paused-projects')).toBe('3')
  })

  it('метка видна в каждом достоверном состоянии кнопки', () => {
    for (const key of ['running', 'stopping', 'paused', 'daemon-down'] as const) {
      const { container, unmount } = render(
        <PipelineButton stateKey={key} activeRuns={2} pausedProjects={2} onToggle={() => {}} />)
      expect(container.querySelector('.pipeline-pp')).not.toBeNull()
      expect(container.querySelector('.pipeline-pp')?.textContent).toContain('пауза в 2 проектах')
      unmount()
    }
  })

  it('нет проектов на паузе — метки нет', () => {
    const { container } = render(
      <PipelineButton stateKey="running" activeRuns={0} pausedProjects={0} onToggle={() => {}} />)
    expect(container.querySelector('.pipeline-pp')).toBeNull()
  })
})

describe('обновление состояния (AC-5.1.1.7)', () => {
  it('событие потока активности перечитывает состояние с задержкой ≤1 c', async () => {
    pipelineStatus.mockResolvedValue(STATUS())
    render(<Harness />)
    await screen.findByText('работает')
    pipelineStatus.mockResolvedValue(STATUS({ paused: true }))
    await act(async () => {
      live.listener?.()
      await new Promise((r) => setTimeout(r, 950)) // дебаунс 800 мс
    })
    expect(await screen.findByText('пауза')).toBeTruthy()
  })

  it('ежеминутный опрос: запрос повторяется раз в 60 c без событий', async () => {
    vi.useFakeTimers()
    pipelineStatus.mockResolvedValue(STATUS())
    render(<Harness />)
    await vi.advanceTimersByTimeAsync(0) // первичный запрос на монтировании
    expect(pipelineStatus).toHaveBeenCalledTimes(1)
    await vi.advanceTimersByTimeAsync(59_000)
    expect(pipelineStatus).toHaveBeenCalledTimes(1)
    await vi.advanceTimersByTimeAsync(1_000)
    expect(pipelineStatus).toHaveBeenCalledTimes(2)
  })

  it('после своего нажатия — сразу из ответа pipeline-pause, затем общим правилом', async () => {
    // первый ответ — «работает», последующие (после постановки) — «пауза»
    pipelineStatus.mockResolvedValueOnce(STATUS()).mockResolvedValue(STATUS({ paused: true }))
    pipelinePause.mockResolvedValue({ ok: true, paused: true, stopRequested: 2 })
    vi.spyOn(window, 'confirm').mockReturnValue(true)
    render(<Harness />)
    await screen.findByText('работает')
    fireEvent.click(button())
    expect(pipelinePause).toHaveBeenCalledWith(true)
    await waitFor(() => expect(button().getAttribute('data-state')).toBe('paused'))
    expect(screen.getByText('пауза')).toBeTruthy()
  })

  it('отказ в подтверждении — пауза не вызывается', async () => {
    pipelineStatus.mockResolvedValue(STATUS())
    vi.spyOn(window, 'confirm').mockReturnValue(false)
    render(<Harness />)
    await screen.findByText('работает')
    fireEvent.click(button())
    expect(pipelinePause).not.toHaveBeenCalled()
  })

  it('ошибка постановки паузы — тост с сообщением, вид не меняется', async () => {
    pipelineStatus.mockResolvedValue(STATUS())
    pipelinePause.mockRejectedValue(new Error('сервер недоступен'))
    vi.spyOn(window, 'confirm').mockReturnValue(true)
    render(<Harness />)
    await screen.findByText('работает')
    fireEvent.click(button())
    await waitFor(() =>
      expect(currentToasts().some((t) => t.kind === 'bad' && t.text.includes('сервер недоступен'))).toBe(true))
    expect(button().getAttribute('data-state')).toBe('running')
  })
})

describe('подтверждения (AC-5.1.1.11)', () => {
  it('постановка называет число агентов N и срок M', async () => {
    pipelineStatus.mockResolvedValue(STATUS({ activeRuns: 2, stopGraceSeconds: 180 }))
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(true)
    render(<Harness />)
    await screen.findByText('работает')
    fireEvent.click(button())
    const text = confirm.mock.calls[0][0] as string
    expect(text).toContain('работающие агенты (2)')
    expect(text).toContain('до 3 минут')
    expect(text).toContain('Паузы проектов не меняются')
    expect(text).toContain('Чат Eve продолжит работать')
  })

  it('снятие предупреждает, что паузы проектов останутся', async () => {
    pipelineStatus.mockResolvedValue(STATUS({ paused: true }))
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(true)
    render(<Harness />)
    await screen.findByText('пауза')
    fireEvent.click(button())
    expect(pipelinePause).toHaveBeenCalledWith(false)
    expect(confirm.mock.calls[0][0] as string).toContain('Паузы проектов останутся')
  })

  it('демон не отвечает: подтверждение предупреждает про остановку, когда заработает', async () => {
    pipelineStatus.mockResolvedValue(STATUS({ daemonAlive: false }))
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(true)
    render(<Harness />)
    await screen.findByText('демон не отвечает')
    fireEvent.click(button())
    const text = confirm.mock.calls[0][0] as string
    expect(text).toContain('не отвечает')
    expect(text).toContain('когда заработает')
  })

  it('чистые функции текстов: M = ceil(секунды/60), шаблоны СТ §5.1.1.2.8', () => {
    expect(graceMinutes(180)).toBe(3)
    expect(graceMinutes(0)).toBe(0)
    expect(graceMinutes(61)).toBe(2)
    expect(pauseConfirmText(2, 180)).toContain('работающие агенты (2) завершат работу с документом передачи — до 3 минут')
    expect(resumeConfirmText()).toContain('Возобновить весь конвейер?')
    expect(resumeConfirmText()).toContain('Паузы проектов останутся.')
  })
})

describe('строка демона в боковой панели (AC-5.1.1.10)', () => {
  it('«Демон не отвечает» старше «ПАУЗА», служебные фазы — как сегодня', () => {
    expect(daemonLineKey('ready', STATUS({ daemonAlive: false, paused: true }))).toBe('down')
    expect(daemonLineKey('ready', STATUS({ daemonAlive: false }))).toBe('down')
    expect(daemonLineKey('ready', STATUS({ paused: true }))).toBe('paused')
    expect(daemonLineKey('ready', STATUS())).toBe('normal')
    expect(daemonLineKey('loading', null)).toBe('normal')
    expect(daemonLineKey('offline', STATUS({ daemonAlive: false }))).toBe('normal')
  })
})

describe('подписи и aria (AC-5.1.1.12)', () => {
  it('метки пауз проектов: 1 проект / N проектов / короткая форма', () => {
    expect(pausedProjectsLabel(1)).toBe('пауза в 1 проекте')
    expect(pausedProjectsLabel(3)).toBe('пауза в 3 проектах')
    expect(pausedProjectsShort(3)).toBe('пауза: 3')
  })

  it('текстовая подсказка кнопки называет состояние и действие нажатия', async () => {
    pipelineStatus.mockResolvedValue(STATUS({ paused: true }))
    render(<Harness />)
    await screen.findByText('пауза')
    const aria = button().getAttribute('aria-label') ?? ''
    expect(aria).toContain('Конвейер на паузе')
    expect(aria).toContain('снять паузу')
    pipelineStatus.mockResolvedValue(STATUS())
    cleanup()
    render(<Harness />)
    await screen.findByText('работает')
    const ariaRun = button().getAttribute('aria-label') ?? ''
    expect(ariaRun).toContain('Конвейер работает')
    expect(ariaRun).toContain('Нажмите, чтобы поставить весь конвейер на паузу')
  })
})

describe('reduced-motion (AC-5.1.1.8)', () => {
  // jsdom не эмулирует prefers-reduced-motion — проверяем структурную гарантию:
  // классы анимации кнопки нейтрализуются в блоке @media (prefers-reduced-motion)
  function reducedMotionBlock(css: string): string {
    const start = css.indexOf('@media (prefers-reduced-motion: reduce)')
    expect(start).toBeGreaterThan(-1)
    let depth = 0
    for (let i = css.indexOf('{', start); i < css.length; i++) {
      if (css[i] === '{') depth++
      else if (css[i] === '}') {
        depth--
        if (depth === 0) return css.slice(start, i + 1)
      }
    }
    return css.slice(start)
  }

  it('анимации кнопки (pulse и calm) гасятся в блоке prefers-reduced-motion', () => {
    // путь от cwd пакета: npm test всегда запускается из корня frontend
    const css = readFileSync(resolve(process.cwd(), 'src/styles.css'), 'utf8')
    const block = reducedMotionBlock(css)
    expect(block).toContain('.dot.pulse')
    expect(block).toContain('.dot.calm')
    expect(block).toContain('animation:none')
  })

  it('анимация есть только в «работает»: pulse при прогонах, calm при нуле', async () => {
    pipelineStatus.mockResolvedValue(STATUS())
    render(<Harness />)
    await screen.findByText('работает')
    expect(dot().className).toContain('pulse')
    for (const key of ['stopping', 'paused', 'daemon-down', 'offline', 'loading'] as const) {
      const { container, unmount } = render(
        <PipelineButton stateKey={key} activeRuns={2} pausedProjects={0} onToggle={() => {}} />)
      const cls = (container.querySelector('.pipeline-btn .dot') as HTMLElement).className
      expect(cls).not.toContain('pulse')
      expect(cls).not.toContain('calm')
      unmount()
    }
  })
})
