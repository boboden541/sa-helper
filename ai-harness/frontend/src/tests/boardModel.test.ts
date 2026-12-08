// Vitest: модель доски — какие колонки показать для выбранных типов задач
// (цепочка «тип → статус → колонка», без дублей) и группировка внутри колонки.
// Чистые функции boardModel.ts без React.

import { describe, expect, it } from 'vitest'
import { buildStatusIndex, type StatusMeta, type TypeStatuses } from '../shared/statusRegistry'
import {
  canceledColumnOf, columnOfStatus, columnsForEdit, columnsForTypes, groupByStatus,
  isCanceled, isClosed, isTerminal, reorderColumns, selectedTypes, sortedColumns,
} from '../features/board/boardModel'
import type { Column } from '../features/board/boardModel'

function st(key: string, label: string, extra: Partial<StatusMeta> = {}): StatusMeta {
  return {
    key, label, terminal: false, closed: false, blocking: false, entry: false, kind: null,
    position: null, aliasColumnId: '', ...extra,
  }
}

const types: TypeStatuses[] = [
  {
    type: 'analyse_task', typeLabel: 'Задача на анализ', statuses: [
      st('pending', 'На рассмотрении', { entry: true, position: 0, aliasColumnId: 'c-review-pending' }),
      st('todo', 'Постановка задачи', { position: 1, aliasColumnId: 'c-statement' }),
      st('audit', 'Аудит кода', { position: 2, aliasColumnId: 'c-audit' }),
      st('debate', 'Дебаты', { position: 3, aliasColumnId: 'c-debate' }),
      st('in_review', 'Ревью спецификации', { position: 4, aliasColumnId: 'c-review-pending' }),
      st('approve', 'На утверждении', { position: 5, aliasColumnId: 'c-approve' }),
      st('done', 'Спецификация утверждена', { terminal: true, closed: true, position: 6, aliasColumnId: 'c-done' }),
      st('blocked', 'Заблокировано', { blocking: true, position: 7, aliasColumnId: 'c-blocked' }),
    ],
  },
  {
    type: 'common_task', typeLabel: 'Задача', statuses: [
      st('pending', 'На рассмотрении', { entry: true, position: 0, aliasColumnId: 'c-review-pending' }),
      st('todo', 'К работе', { position: 1, aliasColumnId: 'c-work' }),
      st('in_progress', 'В работе', { position: 2, aliasColumnId: 'c-progress' }),
      st('done', 'Готово', { terminal: true, closed: true, position: 3, aliasColumnId: 'c-done' }),
      st('blocked', 'Заблокировано', { blocking: true, position: 4, aliasColumnId: 'c-blocked' }),
    ],
  },
  {
    type: 'story', typeLabel: 'История', statuses: [
      st('in_progress', 'В работе', { position: 2, aliasColumnId: 'c-progress' }),
      // «Готово» истории не терминален (архив — «Завершено»), но ребёнок в нём уже закрыт
      st('done', 'Готово', { kind: 'closed', closed: true, position: 6, aliasColumnId: 'c-done' }),
      st('completed', 'Завершено', { terminal: true, closed: true, position: 7 }),
      // «Отменено» истории — терминальный статус в своей колонке (свернутая
      // группа отменённых, AH-191); терминальные колонкиForTypes не показывает
      st('canceled', 'Отменено', { terminal: true, position: 8, aliasColumnId: 'c-canceled' }),
    ],
  },
]

// порядок доски — позиция колонки
const columns: Column[] = [
  { id: 'c-blocked', label: 'Заблокировано', color: '#d93025', position: 9 },
  { id: 'c-review-pending', label: 'На рассмотрении', color: '#9aa0a6', position: 1 },
  { id: 'c-debate', label: 'Дебаты', color: '#a142f4', position: 13 },
  { id: 'c-work', label: 'К работе', color: '#4c8dff', position: 3 },
  { id: 'c-audit', label: 'Аудит кода', color: '#3d63d2', position: 11 },
  { id: 'c-approve', label: 'На утверждении', color: '#25935b', position: 16 },
  { id: 'c-progress', label: 'В работе', color: '#1a73e8', position: 4 },
  { id: 'c-done', label: 'Готово', color: '#1e8e3e', position: 7 },
  { id: 'c-statement', label: 'Постановка задачи', color: '#4c8dff', position: 10 },
  { id: 'c-backlog', label: 'Бэклог', color: '#8792a3', position: 2 },
  { id: 'c-canceled', label: 'Отменено', color: '#8792a3', position: 17 },
]
const idx = buildStatusIndex(types)

describe('columns for the selected task types', () => {
  it('several types: union without duplicates in board order', () => {
    // User Story 1: несколько типов разработки — общий «На рассмотрении» один
    const cols = columnsForTypes(columns, types, ['story', 'common_task'])
    expect(cols.map((c) => c.id)).toEqual([
      'c-review-pending', 'c-work', 'c-progress', 'c-done', 'c-blocked',
    ])
  })

  it('single type: columns in board order, not flow order', () => {
    // User Story 2: «Анализ» — колонки только этого типа, но порядок единый —
    // по позиции колонки на доске: смена фильтра не «прыгает» колонками
    const cols = columnsForTypes(columns, types, ['analyse_task'])
    expect(cols.map((c) => c.label)).toEqual([
      'На рассмотрении', 'Заблокировано', 'Постановка задачи', 'Аудит кода',
      'Дебаты', 'На утверждении',
    ])
  })

  it('empty filter means every type: all columns that have a live status', () => {
    expect([...selectedTypes([], types)]).toEqual(['analyse_task', 'common_task', 'story'])
    const all = columnsForTypes(columns, types, [])
    expect(all.map((c) => c.id)).toContain('c-debate')
    expect(all.map((c) => c.id)).toContain('c-work')
    // общая для всех типов колонка входит один раз
    expect(all.filter((c) => c.id === 'c-review-pending')).toHaveLength(1)
  })

  it('never shows columns without a non-terminal status: terminal-only or unmapped', () => {
    for (const filters of [['analyse_task'], ['common_task'], ['analyse_task', 'common_task']]) {
      const ids = columnsForTypes(columns, types, filters).map((c) => c.id)
      expect(ids).not.toContain('c-done') // «Готово»: у этих типов статус терминальный
      expect(ids).not.toContain('c-backlog') // ни один статус не привязан
    }
    // у истории «Готово» не терминален (ждёт архивирования) — колонка нужна
    expect(columnsForTypes(columns, types, ['story']).map((c) => c.id)).toContain('c-done')
  })

  it('unknown type in the filter gives no columns; input order is untouched', () => {
    expect(columnsForTypes(columns, types, ['ghost'])).toEqual([])
    expect(columns[0].id).toBe('c-blocked')
    expect(sortedColumns(columns)[0].id).toBe('c-review-pending')
  })
})

describe('columns for edit mode', () => {
  it('selected type: every attached column, terminal included, in board order', () => {
    // «Правка доски» имеет модель «какие колонки показывать»: все привязки
    // выбранных типов, включая терминальную «Готово»; порядок — доска
    const cols = columnsForEdit(columns, types, ['analyse_task'])
    expect(cols.map((c) => c.id)).toEqual([
      'c-review-pending', 'c-done', 'c-blocked', 'c-statement', 'c-audit', 'c-debate', 'c-approve',
    ])
  })

  it('empty filter means all types: every column, even without attachments', () => {
    // «Все типы» — вся доска как есть, включая «Бэклог» без привязок
    expect(columnsForEdit(columns, types, []).map((c) => c.id)).toEqual([
      'c-review-pending', 'c-backlog', 'c-work', 'c-progress', 'c-done', 'c-blocked',
      'c-statement', 'c-audit', 'c-debate', 'c-approve', 'c-canceled',
    ])
  })
})

describe('canceled column and cards', () => {
  it('canceledColumnOf: the column the canceled status is attached to; none — empty string', () => {
    const byType = (name: string) => types.find((t) => t.type === name)!
    expect(canceledColumnOf(idx, [byType('story')])).toBe('c-canceled')
    expect(canceledColumnOf(idx, [byType('analyse_task')])).toBe('')
  })

  it('isCanceled: only a terminal status with the key canceled', () => {
    expect(isCanceled(idx, { type: 'story', statusKey: 'canceled' })).toBe(true)
    // терминальный, но не canceled
    expect(isCanceled(idx, { type: 'common_task', statusKey: 'done' })).toBe(false)
    // ключ canceled, но статус нетерминальный
    const soft: TypeStatuses[] = [
      { type: 'soft', typeLabel: 'Soft', statuses: [st('canceled', 'Отменено')] },
    ]
    expect(isCanceled(buildStatusIndex(soft), { type: 'soft', statusKey: 'canceled' })).toBe(false)
    // неизвестный статус
    expect(isCanceled(idx, { type: 'story', statusKey: 'ghost' })).toBe(false)
  })
})

describe('sorting columns', () => {
  it('equal positions keep a stable order regardless of the input order', () => {
    // на стенде «Завершено» и «Постановка задачи» обе имеют позицию 10:
    // порядок внутри дубля решает подпись, а не порядок входного массива
    const statement: Column = { id: 'x-statement', label: 'Постановка задачи', color: '#4c8dff', position: 10 }
    const completed: Column = { id: 'x-completed', label: 'Завершено', color: '#1e8e3e', position: 10 }
    expect(sortedColumns([statement, completed]).map((c) => c.id)).toEqual(['x-completed', 'x-statement'])
    expect(sortedColumns([completed, statement]).map((c) => c.id)).toEqual(['x-completed', 'x-statement'])
    // и вся фикстура целиком: любой порядок входа — один и тот же результат
    expect(sortedColumns([...columns].reverse()).map((c) => c.id))
      .toEqual(sortedColumns(columns).map((c) => c.id))
  })
})

describe('column of a status', () => {
  it('is the column the status is attached to; unknown or unattached status is invisible', () => {
    expect(columnOfStatus(idx, 'common_task', 'in_progress')).toBe('c-progress')
    expect(columnOfStatus(idx, 'common_task', 'ghost')).toBe('')
    expect(columnOfStatus(idx, 'story', 'completed')).toBe('')
  })
})

describe('flags', () => {
  it('terminal and closed come from the registry, not from key literals', () => {
    expect(isTerminal(idx, { type: 'story', statusKey: 'done' })).toBe(false)
    expect(isTerminal(idx, { type: 'common_task', statusKey: 'done' })).toBe(true)
    expect(isClosed(idx, { type: 'story', statusKey: 'done' })).toBe(true)
    expect(isClosed(idx, { type: 'common_task', statusKey: 'in_progress' })).toBe(false)
  })
})

describe('grouping inside a column', () => {
  it('merges equal labels across types, orders groups by flow, keeps the input intact', () => {
    const cards = [
      { type: 'analyse_task', statusKey: 'in_review', code: 'A-2' },
      { type: 'common_task', statusKey: 'pending', code: 'A-3' },
      { type: 'analyse_task', statusKey: 'pending', code: 'A-1' },
    ]
    const groups = groupByStatus(cards, idx, ['analyse_task', 'common_task', 'story'], () => '#111')
    expect(groups.map((g) => g.label)).toEqual(['На рассмотрении', 'Ревью спецификации'])
    expect(groups[0].cards.map((c) => c.code)).toEqual(['A-1', 'A-3'])
    expect(cards.map((c) => c.code)).toEqual(['A-2', 'A-3', 'A-1'])
  })
})

// AH-189 (T3 истории AH-185): перестановка колонок перетаскиванием заголовков
// в «Правке доски». Чистая функция получает только видимый список shown —
// колонки, скрытые фильтром, в перестановку не входят (иначе бы «прыгали»).
describe('reorderColumns: DnD of column headers in board edit mode', () => {
  const cols = (ids: string[]): Column[] =>
    ids.map((id, i) => ({ id, label: id, color: '#000000', position: i + 1 }))

  it('test_ac_t3_1_move_first_to_third: first head drops onto the third — visible get 1..N', () => {
    const shown = cols(['a', 'b', 'c', 'd'])
    const res = reorderColumns(shown, 'a', 'c')
    expect(res?.columns.map((c) => c.id)).toEqual(['b', 'c', 'a', 'd'])
    expect(res?.columns.map((c) => c.position)).toEqual([1, 2, 3, 4])
    // PATCH уходят каждой видимой колонке с изменившейся позицией (1-based);
    // label обязателен в теле PATCH (схема AliasColumnIn: label: str);
    // порядок moved — по новой доске
    expect(res?.moved).toEqual([
      { id: 'b', label: 'b', position: 1 },
      { id: 'c', label: 'c', position: 2 },
      { id: 'a', label: 'a', position: 3 },
    ])
  })

  it('moving backwards: third head drops onto the first place', () => {
    const shown = cols(['a', 'b', 'c', 'd'])
    const res = reorderColumns(shown, 'c', 'a')
    expect(res?.columns.map((c) => c.id)).toEqual(['c', 'a', 'b', 'd'])
    expect(res?.moved).toEqual([
      { id: 'c', label: 'c', position: 1 },
      { id: 'a', label: 'a', position: 2 },
      { id: 'b', label: 'b', position: 3 },
    ])
    // d не сместилась — PATCH ей не нужен
  })

  it('filter subset: positions are renumbered 1..N by the new index (hidden stay untouched)', () => {
    // показаны 3 из 5: x=3, y=7, z=9 — перенумерация по индексу shown, а «y»
    // получает PATCH хотя её индекс не сменился (7 → 3): иначе после снятия
    // фильтра порядок видимых не соответствует доске
    const shown: Column[] = [
      { id: 'x', label: 'x', color: '#000000', position: 3 },
      { id: 'y', label: 'y', color: '#000000', position: 7 },
      { id: 'z', label: 'z', color: '#000000', position: 9 },
    ]
    const res = reorderColumns(shown, 'z', 'x')
    expect(res?.columns.map((c) => [c.id, c.position])).toEqual([['z', 1], ['x', 2], ['y', 3]])
    expect(res?.moved).toEqual([
      { id: 'z', label: 'z', position: 1 },
      { id: 'x', label: 'x', position: 2 },
      { id: 'y', label: 'y', position: 3 },
    ])
  })

  it('no drop target / same id / unknown id — nothing to reorder (null)', () => {
    const shown = cols(['a', 'b'])
    expect(reorderColumns(shown, 'a', 'a')).toBeNull()
    expect(reorderColumns(shown, 'a', 'zzz')).toBeNull()
    expect(reorderColumns(shown, 'zzz', 'a')).toBeNull()
  })

  it('keeps the input intact (no mutation of shown)', () => {
    const shown = cols(['a', 'b', 'c'])
    reorderColumns(shown, 'a', 'c')
    expect(shown.map((c) => [c.id, c.position])).toEqual([['a', 1], ['b', 2], ['c', 3]])
  })
})
