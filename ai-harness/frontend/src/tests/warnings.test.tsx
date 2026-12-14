// Vitest: плашка предупреждений по ТИПУ — СТ FNR_17 §5.1.2 (AC-5.1.2.1…7).
// Заголовок выбирается по kind предупреждения (4.5.2), не по уровню; слово
// «приостановлен» на плашке не употребляется.
// Импорт модуля тянет store.ts (zustand читает localStorage/matchMedia при
// создании стора) — заглушки jsdom ДО импорта, как в narrowFilters.test.tsx:18-26.

import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'

type MqListener = (e: { matches: boolean }) => void

function stubMatchMedia(matches: boolean) {
  const listeners = new Set<MqListener>()
  vi.stubGlobal('matchMedia', vi.fn((query: string) => ({
    matches,
    media: query,
    addEventListener: (_: string, h: MqListener) => { listeners.add(h) },
    removeEventListener: (_: string, h: MqListener) => { listeners.delete(h) },
  })))
}

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

vi.stubGlobal('localStorage', {
  getItem: () => null,
  setItem: () => {},
  removeItem: () => {},
})
stubMatchMedia(false)

const { warningView, WarnBar, NotifRow } = await import('../app/warnings')
const { isTaskCode } = await import('../app/store')

// Фикстуры — состав реального ответа бэкенда (usecase/settings/pipeline.py:75-120):
// проект из projects[] (имя и время проверки пути нужны плашке) и оба вида предупреждений.
const proj = (mnemonic: string, name: string, pathCheckedAt: string | null = null) => ({
  mnemonic, name, paused: false, pathStatus: 'missing',
  pathDetail: 'Каталог не найден', pathCheckedAt, stopping: false,
})
const byName = (...ps: ReturnType<typeof proj>[]) =>
  Object.fromEntries(ps.map((p) => [p.mnemonic, p]))

const pathW = (mnemonic = 'TEST') => ({
  kind: 'project_path_unavailable', level: 'danger',
  message: `Путь проекта ${mnemonic} недоступен`, goto: '#settings/projects',
  project: mnemonic, techDetail: 'Каталог не найден',
})
const providerW = {
  kind: 'no_active_connection', level: 'warn',
  message: 'ИИ-провайдер не подключён: агенты конвейера не запустятся',
  goto: '#settings/providers',
}

describe('warningView: заголовок по типу предупреждения', () => {
  it('AC-5.1.2.1: путь — заголовок по типу, название проекта в тексте, без «приостановлен»', () => {
    const v = warningView(pathW(), byName(proj('TEST', 'Витрина')))
    expect(v.title).toBe('Путь проекта недоступен')
    expect(v.text).toBe('Проект Витрина (TEST): Путь проекта TEST недоступен')
    expect(`${v.title} ${v.text} ${v.tech ?? ''}`).not.toContain('приостановлен')
  })

  it('AC-5.1.2.1: на отрисованной плашке нет слова «приостановлен»', () => {
    render(<WarnBar w={pathW()} projectsByName={byName(proj('TEST', 'Витрина'))} navigate={() => {}} />)
    expect(screen.getByText('Путь проекта недоступен')).toBeTruthy()
    expect(document.body.textContent).not.toContain('приостановлен')
  })

  it('проекта нет в projects[] — мнемоника вместо названия, плашка не падает', () => {
    const v = warningView(pathW(), {})
    expect(v.text).toBe('Проект TEST (TEST): Путь проекта TEST недоступен')
  })

  it('AC-5.1.2.4: провайдер — заголовок по типу, текст без изменений, без техблока', () => {
    const v = warningView(providerW, {})
    expect(v.title).toBe('ИИ-провайдер не подключён')
    expect(v.text).toBe('ИИ-провайдер не подключён: агенты конвейера не запустятся')
    expect(v.tech).toBeUndefined()
  })

  it('AC-5.1.2.6: неизвестный тип — запасной заголовок по уровню, без «приостановлен»', () => {
    expect(warningView({ kind: 'mystery', level: 'danger', message: 'М' }, {}).title).toBe('Требуется внимание')
    expect(warningView({ kind: 'mystery', level: 'warn', message: 'М' }, {}).title).toBe('Предупреждение')
    // тип отсутствует вовсе — тот же запасной выбор
    expect(warningView({ level: 'danger', message: 'М' }, {}).title).toBe('Требуется внимание')
    expect(warningView({ level: 'warn', message: 'М' }, {}).title).toBe('Предупреждение')
    const v = warningView({ kind: 'mystery', level: 'danger', message: 'М' }, {})
    expect(`${v.title} ${v.text}`).not.toContain('приостановлен')
  })
})

describe('WarnBar: техблок и переход', () => {
  it('AC-5.1.2.2: техблок раскрывается — деталь и время проверки', () => {
    render(
      <WarnBar w={pathW()}
        projectsByName={byName(proj('TEST', 'Витрина', '2026-12-12T10:30:00+00:00'))}
        navigate={() => {}} />,
    )
    const summary = screen.getByText('Технические детали')
    const details = summary.closest('details') as HTMLDetailsElement
    expect(details.open).toBe(false)
    fireEvent.click(summary)
    expect(details.open).toBe(true)
    expect(details.textContent).toContain('Каталог не найден')
    expect(details.textContent).toContain('проверено')
    expect(details.textContent).toMatch(/проверено \d{2}\.\d{2}[.,]? \d{2}:\d{2}/)
  })

  it('время проверки неизвестно (null) — только деталь, без «проверено»', () => {
    render(<WarnBar w={pathW()} projectsByName={byName(proj('TEST', 'Витрина'))} navigate={() => {}} />)
    fireEvent.click(screen.getByText('Технические детали'))
    expect(document.body.textContent).toContain('Каталог не найден')
    expect(document.body.textContent).not.toContain('проверено')
  })

  it('AC-5.1.2.3: кнопка ведёт по goto — вкладка «Проекты»', () => {
    const nav = vi.fn()
    render(<WarnBar w={pathW()} projectsByName={byName(proj('TEST', 'Витрина'))} navigate={nav} />)
    fireEvent.click(screen.getByText('Перейти в настройки'))
    expect(nav).toHaveBeenCalledWith('#settings/projects')
  })

  it('AC-5.1.2.4: кнопка провайдера ведёт к подключениям', () => {
    const nav = vi.fn()
    render(<WarnBar w={providerW} projectsByName={{}} navigate={nav} />)
    fireEvent.click(screen.getByText('Перейти в настройки'))
    expect(nav).toHaveBeenCalledWith('#settings/providers')
  })

  it('AC-5.1.2.5: два проблемных проекта — две плашки, каждая со своим проектом', () => {
    render(
      <>
        <WarnBar w={pathW('AH')} projectsByName={byName(proj('AH', 'Харнесс'))} navigate={() => {}} />
        <WarnBar w={pathW('TEST')} projectsByName={byName(proj('AH', 'Харнесс'), proj('TEST', 'Витрина'))} navigate={() => {}} />
      </>,
    )
    expect(document.querySelectorAll('.warnbar').length).toBe(2)
    const body = document.body.textContent ?? ''
    expect(body).toContain('Проект Харнесс (AH): Путь проекта AH недоступен')
    expect(body).toContain('Проект Витрина (TEST): Путь проекта TEST недоступен')
  })
})

describe('NotifRow: клик по уведомлению по виду кода (AC-5.1.2.7)', () => {
  it('код-проект (мнемоника) → «Проекты», без резолва уведомления', () => {
    const nav = vi.fn()
    const resolve = vi.fn()
    render(
      <NotifRow n={{ id: 'n1', code: 'TEST', message: 'Путь проекта TEST недоступен' }}
        navigate={nav} onResolve={resolve} />,
    )
    expect(screen.getByText('клик — открыть проекты')).toBeTruthy()
    fireEvent.click(screen.getByText('Путь проекта TEST недоступен'))
    expect(nav).toHaveBeenCalledWith('#settings/projects')
    expect(resolve).not.toHaveBeenCalled()
  })

  it('код задачи → карточка задачи, уведомление снимается', () => {
    const nav = vi.fn()
    const resolve = vi.fn()
    render(
      <NotifRow n={{ id: 'n2', code: 'AH-123', message: 'Задача ждёт человека' }}
        navigate={nav} onResolve={resolve} />,
    )
    expect(screen.getByText('клик — открыть задачу')).toBeTruthy()
    fireEvent.click(screen.getByText('Задача ждёт человека'))
    expect(nav).toHaveBeenCalledWith('#AH-123')
    expect(resolve).toHaveBeenCalledWith('n2')
  })
})

describe('isTaskCode: единый источник правила с parseHash', () => {
  it('код задачи — да; мнемоника проекта, мусор — нет', () => {
    expect(isTaskCode('AH-123')).toBe(true)
    expect(isTaskCode('ah-12')).toBe(true)
    expect(isTaskCode('AH-123/page')).toBe(true)
    expect(isTaskCode('TEST')).toBe(false)
    expect(isTaskCode('AH-')).toBe(false)
    expect(isTaskCode('')).toBe(false)
  })
})
