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

// порядок доски — по позиции колонки; при дубле позиции решает подпись, чтобы
// порядок не зависел от порядка входного массива (на стенде «Завершено» и
// «Постановка задачи» обе имеют позицию 10 — иначе сортировка «плавает»)
export function sortedColumns(columns: Column[]): Column[] {
  return [...columns].sort((a, b) => a.position - b.position || a.label.localeCompare(b.label, 'ru'))
}

// выбранные типы: пустой фильтр = все известные типы
export function selectedTypes(filters: string[], types: TypeStatuses[]): Set<string> {
  return new Set(filters.length ? filters : types.map((t) => t.type))
}

// Колонки выбранных типов: объединение колонок, куда привязаны их нетерминальные
// статусы, без дублей. Порядок единый и всегда по позиции колонки на доске —
// один тип или несколько: смена фильтра не должна «прыгать» колонками.
export function columnsForTypes(
  columns: Column[], types: TypeStatuses[], filters: string[],
): Column[] {
  const selected = selectedTypes(filters, types)
  const used = new Set<string>()
  for (const t of types) {
    if (!selected.has(t.type)) continue
    for (const s of t.statuses) {
      if (s.terminal || !s.aliasColumnId) continue
      used.add(s.aliasColumnId)
    }
  }
  return sortedColumns(columns).filter((c) => used.has(c.id))
}

// «Правка доски»: какие колонки вообще существуют в выбранном срезе. Пустой
// фильтр («Все типы») — вся доска, включая колонки без привязок; выбраны
// конкретные типы — только колонки, к которым привязан хотя бы один их статус
// (терминальный или нет: терминальные «Готово»/«Отменено» двигать тоже можно).
// Порядок — тот же единый порядок доски; контракт для панели «Правка доски».
export function columnsForEdit(
  columns: Column[], types: TypeStatuses[], filters: string[],
): Column[] {
  if (!filters.length) return sortedColumns(columns)
  const selected = selectedTypes(filters, types)
  const used = new Set<string>()
  for (const t of types) {
    if (!selected.has(t.type)) continue
    for (const s of t.statuses) {
      if (!s.aliasColumnId) continue
      used.add(s.aliasColumnId)
    }
  }
  return sortedColumns(columns).filter((c) => used.has(c.id))
}

// Перестановка колонок перетаскиванием заголовков в «Правке доски» (AH-189):
// from встаёт на место to, видимые колонки перенумеровываются 1..N по новому
// индексу. На вход — только видимый список shown (какой состав показывать,
// решают columnsForTypes/columnsForEdit): колонки, скрытые фильтром, не
// входят в перестановку и патчатся только их PATCH-и. moved — тела PATCH
// {label, position}: label обязателен в схеме AliasColumnIn (flow.py).
// null — переставлять нечего (drop мимо, тот же id, нет одного из id).
export function reorderColumns(
  shown: Column[], fromId: string, toId: string,
): { columns: Column[]; moved: { id: string; label: string; position: number }[] } | null {
  const order = shown.map((c) => c.id)
  const fromIdx = order.indexOf(fromId)
  const toIdx = order.indexOf(toId)
  if (fromIdx < 0 || toIdx < 0 || fromIdx === toIdx) return null
  order.splice(toIdx, 0, ...order.splice(fromIdx, 1))
  const positionOf = new Map(order.map((id, i) => [id, i + 1]))
  const byId = new Map(shown.map((c) => [c.id, c]))
  const columns = order.map((id) => {
    const c = byId.get(id)!
    const p = positionOf.get(id)!
    return p === c.position ? c : { ...c, position: p }
  })
  const moved = columns
    .filter((c) => c.position !== byId.get(c.id)!.position)
    .map((c) => ({ id: c.id, label: c.label, position: c.position }))
  return { columns, moved }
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

// карта отменена — канон домена: терминальный статус с ключом canceled
// (свёрнутая колонка «Отменено», side-page отменённых); просто терминальный
// («Готово» задачи) — не отменён
export function isCanceled(idx: StatusIndex, card: CardRef): boolean {
  return Boolean(idx[statusId(card.type, card.statusKey)]?.terminal) && card.statusKey === 'canceled'
}

// колонка «Отменено» для свёрнутой группы: куда привязан статус canceled хотя
// бы одного из переданных типов (они уже отфильтрованы вызывающим); '' —
// ни у одного выбранного типа такого статуса нет или он не привязан к колонке
export function canceledColumnOf(idx: StatusIndex, types: TypeStatuses[]): string {
  for (const t of types) {
    const col = idx[statusId(t.type, 'canceled')]?.aliasColumnId
    if (col) return col
  }
  return ''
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
