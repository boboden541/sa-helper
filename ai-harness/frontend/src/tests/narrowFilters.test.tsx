import { afterEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, renderHook } from '@testing-library/react'

type MqListener = (e: { matches: boolean }) => void

function stubMatchMedia(matches: boolean) {
  const listeners = new Set<MqListener>()
  vi.stubGlobal('matchMedia', vi.fn((query: string) => ({
    matches,
    media: query,
    addEventListener: (_: string, h: MqListener) => { listeners.add(h) },
    removeEventListener: (_: string, h: MqListener) => { listeners.delete(h) },
  })))
  return { fire: (m: boolean) => listeners.forEach((h) => h({ matches: m })) }
}

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

// jsdom не умеет window.matchMedia, а импорт App тянет store.ts, который
// читает matchMedia и localStorage при создании стора: ставим заглушки
// ДО импорта модуля (в node localStorage без файла нерабочий — даём пустой)
vi.stubGlobal('localStorage', {
  getItem: () => null,
  setItem: () => {},
  removeItem: () => {},
})
stubMatchMedia(false)
const { useNarrowFilters } = await import('../app/App')

describe('useNarrowFilters', () => {
  it('wide: false', () => {
    stubMatchMedia(false)
    const { result } = renderHook(() => useNarrowFilters())
    expect(result.current).toBe(false)
  })

  it('narrow: true, follows media query', () => {
    const mq = stubMatchMedia(true)
    const { result } = renderHook(() => useNarrowFilters())
    expect(result.current).toBe(true)
    act(() => mq.fire(false))
    expect(result.current).toBe(false)
    act(() => mq.fire(true))
    expect(result.current).toBe(true)
  })
})
