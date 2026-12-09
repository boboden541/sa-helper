// Модель блока «Здоровье конвейера»: плитки, тревоги и формат чисел.
// Чистые функции — без React (vitest).

export type PipelineHealth = {
  hours: number
  runs: { total: number; success: number; failed: number; interrupted: number; blocked: number; waste_share: number }
  tokens: { total: number; waste: number; waste_share: number }
  agent_hours: number
  consents: { total: number; expired: number; avg_wait_minutes: number }
  auto_transitions: { code: string; count: number }[]
  top_waste_tasks: { code: string; runs: number; tokens: number }[]
  alerts: { code: string; message: string }[]
}

export type Tile = { label: string; value: string; hint?: string }

export function formatTokens(n: number): string {
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(1)} млн`
  if (n >= 1_000) return `${Math.round(n / 1_000)} тыс.`
  return String(n)
}

export function percentShare(share: number): string {
  return `${Math.round(share * 100)}%`
}

export function tiles(h: PipelineHealth): Tile[] {
  return [
    {
      label: 'Прогоны',
      value: `${h.runs.total}`,
      hint: `успех ${h.runs.success} · повторная работа ${percentShare(h.runs.waste_share)}`,
    },
    {
      label: 'Токены',
      value: formatTokens(h.tokens.total),
      hint: `в повторах ${formatTokens(h.tokens.waste)} (${percentShare(h.tokens.waste_share)})`,
    },
    { label: 'Время агентов', value: `${h.agent_hours} ч` },
    {
      label: 'Согласия',
      value: `${h.consents.total}`,
      hint:
        h.consents.total > 0
          ? `ожидание ${h.consents.avg_wait_minutes} мин · истекло ${h.consents.expired}`
          : undefined,
    },
  ]
}

export function alertsOf(h: PipelineHealth): string[] {
  const out = h.alerts.map((a) => a.message)
  for (const f of h.auto_transitions) {
    if (f.count >= 40 && !out.some((m) => m.includes(f.code))) {
      out.push(`История ${f.code}: ${f.count} автопереходов за окно`)
    }
  }
  return out
}
