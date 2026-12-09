import { describe, expect, it } from 'vitest'
import { alertsOf, formatTokens, percentShare, tiles } from '../features/settings/pipelineHealth'
import type { PipelineHealth } from '../features/settings/pipelineHealth'

const h: PipelineHealth = {
  hours: 24,
  runs: { total: 119, success: 67, failed: 40, interrupted: 11, blocked: 1, waste_share: 0.44 },
  tokens: { total: 216_500_000, waste: 94_000_000, waste_share: 0.43 },
  agent_hours: 25.6,
  consents: { total: 219, expired: 13, avg_wait_minutes: 1.7 },
  auto_transitions: [{ code: 'AH-193', count: 110 }],
  top_waste_tasks: [{ code: 'AH-192', runs: 12, tokens: 21_000_000 }],
  alerts: [{ code: 'waste_share', message: 'Неуспешных прогонов 52 из 119 за 24 ч — больше половины работы переделывается' }],
}

describe('pipelineHealth', () => {
  it('форматирует токены по масштабу', () => {
    expect(formatTokens(216_500_000)).toBe('216.5 млн')
    expect(formatTokens(94_000_000)).toBe('94.0 млн')
    expect(formatTokens(12_400)).toBe('12 тыс.')
    expect(formatTokens(900)).toBe('900')
  })

  it('доля — проценты', () => {
    expect(percentShare(0.43)).toBe('43%')
    expect(percentShare(0)).toBe('0%')
  })

  it('плитки несут подсказки повторной работы и ожидания', () => {
    const ts = tiles(h)
    expect(ts.find((t) => t.label === 'Прогоны')?.hint).toContain('повторная работа 44%')
    expect(ts.find((t) => t.label === 'Токены')?.hint).toContain('94.0 млн')
    expect(ts.find((t) => t.label === 'Согласия')?.hint).toContain('1.7 мин')
  })

  it('тревоги: из alerts + автопереходы сверх порога', () => {
    const a = alertsOf(h)
    expect(a.some((m) => m.includes('52 из 119'))).toBe(true)
    expect(a.some((m) => m.includes('AH-193') && m.includes('110'))).toBe(true)
    // без аномалий — пусто
    const quiet: PipelineHealth = { ...h, alerts: [], auto_transitions: [{ code: 'AH-1', count: 3 }] }
    expect(alertsOf(quiet)).toEqual([])
  })
})
