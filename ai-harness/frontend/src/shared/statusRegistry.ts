// Реестр статусов всех типов задач (/api/v1/all-statuses): подписи, флаги,
// порядок в flow и привязка к колонке доски. Один источник для доски, списка и
// карточки — статус с «нестандартным» ключом (этап конвейера анализа) получает
// свою подпись из данных, а не из словаря в коде.

import { useMemo, useSyncExternalStore } from 'react'

export interface StatusMeta {
  key: string
  label: string
  terminal: boolean
  // «закрытый» ребёнок истории (канон домена CHILD_CLOSED): шире терминального
  closed: boolean
  blocking: boolean
  entry: boolean
  kind: string | null
  position: number | null
  aliasColumnId: string
}

export interface TypeStatuses {
  type: string
  typeLabel: string
  statuses: StatusMeta[]
}

// «тип|статус» — ключ, под которым статусы живут в индексе доски
export type StatusIndex = Record<string, StatusMeta>

let cache: TypeStatuses[] = []
const listeners = new Set<() => void>()

export function getStatuses(): TypeStatuses[] {
  return cache
}

export function subscribeStatuses(fn: () => void): () => void {
  listeners.add(fn)
  return () => { listeners.delete(fn) }
}

export async function reloadStatuses(): Promise<void> {
  try {
    const res = await fetch('/api/v1/all-statuses')
    const data = await res.json()
    cache = Array.isArray(data) ? normalize(data) : []
  } catch {
    return // без реестра доска работает по словарю-фолбэку
  }
  listeners.forEach((fn) => fn())
}

export function useStatuses(): TypeStatuses[] {
  return useSyncExternalStore(subscribeStatuses, getStatuses, getStatuses)
}

let inflight: Promise<void> | null = null

// загрузить один раз на сессию (доска обновляет реестр явным reloadStatuses)
export function ensureStatuses(): Promise<void> {
  if (cache.length > 0) return Promise.resolve()
  inflight ??= reloadStatuses().finally(() => { inflight = null })
  return inflight
}

// сервер присылает флаги/порядок всегда, но фолбэк на старый ответ безопаснее,
// чем undefined в разметке
function normalize(raw: TypeStatuses[]): TypeStatuses[] {
  return raw.map((t) => ({
    type: t.type,
    typeLabel: t.typeLabel,
    statuses: (t.statuses ?? []).map((s, i) => ({
      key: s.key,
      label: s.label,
      terminal: Boolean(s.terminal),
      closed: s.closed === undefined ? Boolean(s.terminal) : Boolean(s.closed),
      blocking: Boolean(s.blocking),
      entry: Boolean(s.entry),
      kind: s.kind ?? null,
      position: typeof s.position === 'number' ? s.position : i,
      aliasColumnId: s.aliasColumnId ?? '',
    })),
  }))
}

export function statusId(type: string, statusKey: string): string {
  return `${type}|${statusKey}`
}

export function buildStatusIndex(types: TypeStatuses[]): StatusIndex {
  const idx: StatusIndex = {}
  for (const t of types) for (const s of t.statuses) idx[statusId(t.type, s.key)] = s
  return idx
}

export function useStatusIndex(): { types: TypeStatuses[]; idx: StatusIndex } {
  const types = useStatuses()
  return useMemo(() => ({ types, idx: buildStatusIndex(types) }), [types])
}
