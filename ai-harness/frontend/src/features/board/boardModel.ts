// Модель доски — чистые функции без React: какие колонки показать для выбранных
// типов задач и группировка внутри колонки. Доска
// лишь рисует результат (Board.tsx); логика покрыта юнит-тестами
// (tests/boardModel.test.ts).
//
// Колонки никогда не сжимаются: какие из них показать, решает цепочка
// «тип задачи → статусная модель → статус → колонка» (привязка задаётся в
// «Правка доски → статусы»). Выбрано несколько типов — колонки объединяются
// без дублей.

import type { StatusIndex, StatusMeta, TypeStatuses } from '../../shared/statusRegistry'
import { statusId } from '../../shared/statusRegistry'

export interface Column { id: string; label: string; color: string; position: number }

export const FALLBACK_COLOR = '#8792a3'

export interface CardRef { type: string; statusKey: string }

export function sortedColumns(columns: Column[]): Column[] {
  return [...columns].sort((a, b) => a.position - b.position)
}

// выбранные типы: пустой фильтр = все известные типы
export function selectedTypes(filters: string[], types: TypeStatuses[]): Set<string> {
  return new Set(filters.length ? filters : types.map((t) => t.type))
}

// Колонки выбранных типов: объединение колонок, куда привязаны их нетерминальные
// статусы, без дублей. Один тип — порядок flow (по первому статусу в колонке),
// несколько — порядок доски (позиция колонки).
export function columnsForTypes(
  columns: Column[], types: TypeStatuses[], filters: string[],
): Column[] {
  const selected = selectedTypes(filters, types)
  const firstPos = new Map<string, number>()
  for (const t of types) {
    if (!selected.has(t.type)) continue
    for (const s of t.statuses) {
      if (s.terminal || !s.aliasColumnId) continue
      firstPos.set(s.aliasColumnId, Math.min(firstPos.get(s.aliasColumnId) ?? 9999, s.position ?? 9999))
    }
  }
  const cols = sortedColumns(columns).filter((c) => firstPos.has(c.id))
  if (filters.length === 1) {
    cols.sort((a, b) => (firstPos.get(a.id) ?? 0) - (firstPos.get(b.id) ?? 0))
  }
  return cols
}

// колонка, в которой лежит задача; '' — статус не привязан (задача не видна)
export function columnOfStatus(idx: StatusIndex, type: string, statusKey: string): string {
  return idx[statusId(type, statusKey)]?.aliasColumnId ?? ''
}

export function isTerminal(idx: StatusIndex, card: CardRef): boolean {
  return Boolean(idx[statusId(card.type, card.statusKey)]?.terminal)
}

// «закрытый» ребёнок истории — канон домена (CHILD_CLOSED), шире терминального:
// «Готово» до архивирования уже закрыт; счётчик полосы истории считает по нему
export function isClosed(idx: StatusIndex, card: CardRef): boolean {
  return Boolean(idx[statusId(card.type, card.statusKey)]?.closed)
}

export interface StatusGroup<T extends CardRef> { id: string; label: string; color: string; cards: T[] }

// группировка карточек колонки по статусу: в общей колонке рядом лежат,
// например, разработка и ревью — подзаголовок возвращает этапу имя. Одинаковые
// подписи разных типов сливаются (три «В работе» — одна группа)
export function groupByStatus<T extends CardRef>(
  cards: T[], idx: StatusIndex, typeOrder: string[], colorOf: (card: T) => string,
): StatusGroup<T>[] {
  const rank = (card: T): number => {
    const meta = idx[statusId(card.type, card.statusKey)]
    if (!meta) return 9999
    const t = typeOrder.indexOf(card.type)
    return (t < 0 ? 99 : t) * 1000 + (meta.position ?? 999)
  }
  const groups = new Map<string, StatusGroup<T>>()
  for (const card of [...cards].sort((a, b) => rank(a) - rank(b))) {
    const meta = idx[statusId(card.type, card.statusKey)]
    const label = meta?.label ?? card.statusKey
    if (!groups.has(label)) {
      groups.set(label, { id: label, label, color: colorOf(card), cards: [] })
    }
    groups.get(label)!.cards.push(card)
  }
  return [...groups.values()]
}

export function metaOf(idx: StatusIndex, type: string, statusKey: string): StatusMeta | undefined {
  return idx[statusId(type, statusKey)]
}

export function typeOrderOf(types: TypeStatuses[]): string[] {
  return types.map((t) => t.type)
}
