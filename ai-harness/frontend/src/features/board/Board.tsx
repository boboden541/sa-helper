// Доска — DOM design_mockup/app.js:726-854. DnD на dnd-kit (pointer-based):
// карточка тянется с курсором, разрешённые колонки подсвечиваются (.cell.ok/.over),
// запрет решается при применении с человекочитаемым toast (ФТ-ah-16).
//
// Какие колонки показать, решает цепочка «тип задачи → статусная модель →
// статус → колонка» (boardModel.ts): фильтр типов множественный, колонки
// выбранных типов объединяются без дублей и никогда не сжимаются. Внутри
// колонки карточки сгруппированы по статусу. Полосы — как в исходной доске:
// каждая история — своя полоса с шевроном (задачи истории сворачиваются под
// него), задачи вне истории — общая полоса «Без истории» без шеврона.

import { DndContext, DragOverlay, PointerSensor, pointerWithin, useSensor, useSensors,
  useDraggable, useDroppable,
  type DragEndEvent, type DragOverEvent, type DragStartEvent } from '@dnd-kit/core'
import { useEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react'
import type { MouseEvent as ReactMouseEvent, PointerEvent as ReactPointerEvent } from 'react'
import { api, type TaskCard } from '../../api/client'
import { currentLive, subscribeLive } from '../../shared/live'
import type { LiveTask } from '../../shared/live'
import { ALIAS_OF } from '../../shared/refs'
import { PrioBadge, StChip, XIcon } from '../../shared/chips'
import { toast } from '../../shared/toast'
import { reloadStatuses, statusId, useStatusIndex } from '../../shared/statusRegistry'
import { showUndoToast } from './undoToast'
import { ColmapPanel } from './ColmapPanel'
import { TaskCardView } from './TaskCard'
import { STATUS_COLORS } from './dndColors'
import { decayVelocity, delimiterEdge, tiltDir, tiltOfVelocity, smoothVelocity,
  velocityOf } from './colDragFeedback'
import {
  FALLBACK_COLOR, type Column, type StatusGroup,
  canceledColumnOf, columnOfStatus, columnsForEdit, columnsForTypes, groupByStatus, isClosed, isTerminal,
  reorderColumns, sortedColumns, typeOrderOf,
} from './boardModel'

// Фолбэк на дефолтные метки — только пока реестр /all-statuses не догрузился.
const KEY_BY_LABEL: Record<string, string> = {
  'На рассмотрении': 'pending', 'Бэклог': 'backlog', 'К работе': 'todo', 'В работе': 'progress',
  'На ревью': 'review', 'На тестировании': 'testing', 'Готово': 'done',
  'Заблокировано': 'blocked', 'Отменено': 'canceled',
}

const RANK: Record<string, number> = { critical: 0, high: 1, medium: 2, low: 3 }

interface CardLook { statusLabel?: string; statusColor?: string }

function sortCards(a: TaskCard, b: TaskCard): number {
  const sa = (RANK[a.priority] ?? 9) * 10 + (a.type === 'bug' ? 4 : 0)
  const sb = (RANK[b.priority] ?? 9) * 10 + (b.type === 'bug' ? 4 : 0)
  return sa !== sb ? sb - sa : a.code.localeCompare(b.code)
}

function plural(n: number): string {
  const mod10 = n % 10
  const mod100 = n % 100
  if (mod10 === 1 && mod100 !== 11) return 'задача'
  if (mod10 >= 2 && mod10 <= 4 && (mod100 < 12 || mod100 > 14)) return 'задачи'
  return 'задач'
}

function useLiveMap(): Record<string, LiveTask> {
  return useSyncExternalStore(subscribeLive, currentLive)
}

function openTask(code: string, page = false): void {
  window.location.hash = `#${code}${page ? '/page' : ''}`
}

// AH-228 (AC-7): prefers-reduced-motion — отключать наклон и дроп-анимацию.
// jsdom (юнит-тесты доски) matchMedia не предоставляет — гвард обязателен.
function prefersReducedMotion(): boolean {
  return typeof window.matchMedia === 'function'
    && window.matchMedia('(prefers-reduced-motion: reduce)').matches
}

function Chev({ open, label, onClick }: {
  open: boolean
  label: string
  onClick?: (e: ReactMouseEvent) => void
}) {
  return (
    <button type="button" className="chev" aria-label={label} onClick={onClick}>
      <svg width="12" height="12" viewBox="0 0 12 12" style={{ transform: open ? 'none' : 'rotate(-90deg)' }}>
        <path d="M2.5 4l3.5 4 3.5-4" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" />
      </svg>
    </button>
  )
}

function DraggableCard({ task, merged, look }: { task: TaskCard; merged: boolean; look: CardLook }) {
  const live = useLiveMap()[task.code]
  const { attributes, listeners, setNodeRef, transform, isDragging } = useDraggable({ id: task.code })
  const style = transform
    ? { transform: `translate3d(${transform.x}px, ${transform.y}px, 0)`, zIndex: 40 }
    : undefined
  return (
    <div ref={setNodeRef} style={style} {...listeners} {...attributes}
      className={isDragging ? 'card-dragging-src' : ''}>
      <TaskCardView task={task} merged={merged} live={live}
        statusLabel={look.statusLabel} statusColor={look.statusColor}
        onOpen={() => openTask(task.code)} onOpenPage={() => openTask(task.code, true)} />
    </div>
  )
}

function Cell({ laneId, column, allowed, dragging, groups, showChip, lookOf }: {
  laneId: string
  column: Column
  allowed: boolean
  dragging: boolean
  groups: StatusGroup<TaskCard>[]
  showChip: boolean
  lookOf: (t: TaskCard) => CardLook
}) {
  const { setNodeRef, isOver } = useDroppable({
    id: `${laneId}|${column.id}`, data: { colId: column.id, label: column.label },
  })
  const filled = groups.some((g) => g.cards.length > 0)
  return (
    <div ref={setNodeRef}
      className={`cell ${allowed && dragging ? 'ok' : ''} ${isOver && allowed && dragging ? 'over' : ''}`}
      style={{ ['--colc' as string]: filled || dragging ? column.color : 'transparent' }}
      data-drop={column.label} data-col={column.id}>
      {groups.map((g) => g.cards.length > 0 ? (
        <div key={g.id} className="grp">
          {showChip ? (
            <div className="grp-h">
              <span className="sdot" style={{ background: g.color }} />
              {g.label}
              <span className="n num">{g.cards.length}</span>
            </div>
          ) : null}
          {g.cards.map((t) => (
            <DraggableCard key={t.code} task={t} merged={showChip} look={lookOf(t)} />
          ))}
        </div>
      ) : null)}
    </div>
  )
}

// Палитра цвета колонки — DOM-поповер рядом с кнопкой. Вынесено из onClick
// заголовка: кнопка теперь внутри draggable-контейнера EditColHead (AH-189).
// NB: PATCH {color} без label отклоняется схемой AliasColumnIn (label обязателен,
// flow.py) — смены цвета на стенде нет и до AH-189, это вне границ T3.
function openColorPalette(btn: HTMLButtonElement, col: Column, reloadColumns: () => void): void {
  const pop = document.createElement('div')
  pop.className = 'palette-pop'
  ;['#c07d1e', '#8792a3', '#1f8fb5', '#3d63d2', '#7d4fd1', '#c2601a', '#25935b', '#cf4436', '#5a6472'].forEach((c) => {
    const b = document.createElement('button')
    b.style.background = c
    b.onclick = () => {
      void api.updateColumn(col.id, { color: c }).then(reloadColumns)
      pop.remove()
    }
    pop.appendChild(b)
  })
  document.body.appendChild(pop)
  const r = btn.getBoundingClientRect()
  pop.style.left = `${r.left}px`
  pop.style.top = `${r.bottom + 6}px`
  const close = (ev: MouseEvent) => {
    if (!pop.contains(ev.target as Node)) { pop.remove(); document.removeEventListener('mousedown', close) }
  }
  setTimeout(() => document.addEventListener('mousedown', close))
}

// Заголовок колонки в «Правке доски» — он же handle перетаскивания (AH-189).
// id draggable/droppable = `col:<columnId>` с префиксом: не смешивается с DnD
// карточек (id = task.code). Слушатели pointerdown — на контейнере; на кнопках
// цвета/«статусы»/«✕» и инпуте имени pointerdown не доходит до контейнера
// (stopPropagation) — клик по ним drag не начинает. transform от dnd-kit к
// исходнику НЕ применяется (AH-228): он остаётся в сетке приглушённым
// (.dragging), а за курсором летит копия — DragOverlay с «болтанием».
// delim — делиметр места вставки на грани цели; сторону считает delimiterEdge
// (левая при тяге влево, правая при тяге вправо — инвариант «drop встанет
// ровно в делиметр», см. colDragFeedback.ts).
function EditColHead({ col, mapped, delim, onColor, onRename, onMap, onDelete }: {
  col: Column
  mapped: boolean
  delim?: 'left' | 'right'
  onColor: (btn: HTMLButtonElement) => void
  onRename: (label: string) => void
  onMap: () => void
  onDelete: () => void
}) {
  const { attributes, listeners, setNodeRef, isDragging } = useDraggable({
    id: `col:${col.id}`, data: { colId: col.id },
  })
  const { setNodeRef: setDropRef, isOver } = useDroppable({
    id: `col:${col.id}`, data: { colId: col.id },
  })
  const noDrag = (e: ReactPointerEvent) => e.stopPropagation()
  return (
    <div ref={(el) => { setNodeRef(el); setDropRef(el) }}
      {...listeners} {...attributes}
      className={[
        'col-head edit',
        isDragging ? 'dragging' : '',
        isOver ? 'over' : '',
        delim ? `delim-${delim}` : '',
      ].filter(Boolean).join(' ')}
      style={{ ['--st' as string]: col.color }} data-col={col.id}
      title={mapped ? undefined : 'К колонке не привязан ни один статус — на доске она не показывается'}>
      <button className="cdot clickable" title="Цвет колонки" onPointerDown={noDrag}
        onClick={(e) => onColor(e.currentTarget)}>
        <span style={{ background: col.color, width: 8, height: 8, borderRadius: 3, display: 'block' }} />
      </button>
      <input className="colh-name" defaultValue={col.label} onPointerDown={noDrag}
        onBlur={(e) => onRename(e.target.value)} />
      <span className="colh-key">{col.position}</span>
      <button className="colh-map" title="Assign statuses" onPointerDown={noDrag}
        onClick={onMap}>статусы</button>
      <button className="colh-x" title="Удалить колонку" onPointerDown={noDrag} onClick={onDelete}>✕</button>
    </div>
  )
}

export function Board({ tasks, reload, boardEdit, typeFilters = [], canceled = [] }: {
  tasks: TaskCard[]
  reload: () => void
  boardEdit: boolean
  typeFilters?: string[]
  canceled?: TaskCard[]
}) {
  const [columns, setColumns] = useState<Column[]>([])
  const { types, idx } = useStatusIndex()
  const editMode = boardEdit
  const [colMapFor, setColMapFor] = useState<string | null>(null)
  const [collapsed, setCollapsed] = useState<Record<string, boolean>>({})
  const [allowedCols, setAllowedCols] = useState<Record<string, boolean> | null>(null)
  const [dragCode, setDragCode] = useState<string | null>(null)
  const [hint, setHint] = useState<string | null>(null)
  const [canceledOpen, setCanceledOpen] = useState(false)
  // AH-228: контур колонок — захваченный заголовок (для DragOverlay) и
  // делиметр места вставки (цель + сторона грани, см. delimiterEdge)
  const [colDrag, setColDrag] = useState<{
    colId: string; label: string; color: string; position: number
  } | null>(null)
  const [colDelim, setColDelim] = useState<{ colId: string; side: 'left' | 'right' } | null>(null)
  const overlayRef = useRef<HTMLDivElement | null>(null)
  const sensors = useSensors(useSensor(PointerSensor, { activationConstraint: { distance: 4 } }))

  useEffect(() => { void reloadStatuses(); reloadColumns() }, [])

  const haveRegistry = Object.keys(idx).length > 0
  // AH-228 (AC-7): prefers-reduced-motion — дроп-анимация оверлея отключается
  // (исчезает мгновенно); наклон гасит matchMedia-гвард в эффекте «болтания».
  // Чтение на рендере, а не в useMemo: emulateMedia может смениться на живой
  // странице — следующий рендер подхватит актуальное значение.
  const reducedMotion = prefersReducedMotion()
  // колонки выбранных типов: в просмотре — без терминальных, в «Правке доски» —
  // колонки статусов выбранных типов (терминальные тоже: их двигать можно),
  // колонки без привязок — только при «Все»; пустые не сжимаются
  const shown = useMemo<Column[]>(() => {
    if (!haveRegistry) return sortedColumns(columns)
    if (editMode) return columnsForEdit(columns, types, typeFilters)
    return columnsForTypes(columns, types, typeFilters)
  }, [editMode, haveRegistry, columns, types, typeFilters])
  const shownIds = useMemo(() => new Set(shown.map((c) => c.id)), [shown])
  // колонка без единого привязанного статуса в правке помечается подсказкой
  const mapped = useMemo(
    () => new Set(Object.values(idx).map((m) => m.aliasColumnId).filter(Boolean)),
    [idx],
  )

  // Свёрнутая хвостовая колонка «Отменено» (AH-191, T5): колонка canceled
  // ищется по ВСЕМ типам — видна при любом фильтре типов (AC-T5-1). В
  // просмотре columnsForTypes терминальные колонки не показывает, поэтому
  // «Отменено» всегда рисуется свёрнутой; в «Правке доски» она обычная
  // колонка (columnsForEdit) — свёрнутая там не рисуется (AC-T5-6).
  const canceledId = canceledColumnOf(idx, types)
  const showCollapsed = !editMode && canceledId !== '' && !shownIds.has(canceledId)
  const canceledColor = columns.find((c) => c.id === canceledId)?.color ?? FALLBACK_COLOR

  // Фейды по краям полотна: «за краем есть ещё колонки» — доска скроллится
  // внутри своего контейнера, и без подсказки это неочевидно. Пересчёт —
  // на скролле, смене набора колонок и ресайзе окна; jsdom layout не считает,
  // в тестах оба фейда просто выключены
  const scrollRef = useRef<HTMLElement | null>(null)
  const [edgeL, setEdgeL] = useState(false)
  const [edgeR, setEdgeR] = useState(false)
  const updateEdges = () => {
    const el = scrollRef.current
    if (!el) return
    setEdgeL(el.scrollLeft > 4)
    setEdgeR(el.scrollLeft + el.clientWidth < el.scrollWidth - 4)
  }
  useEffect(() => { updateEdges() }, [shown.length, showCollapsed])
  useEffect(() => {
    window.addEventListener('resize', updateEdges)
    return () => window.removeEventListener('resize', updateEdges)
  }, [])

  // «тип|статус» → колонка; статус без колонки на доске не виден (§14).
  const colIdOfStatus = (type: string, statusKey: string): string => {
    if (haveRegistry) return columnOfStatus(idx, type, statusKey)
    const alias = ALIAS_OF[statusKey] ?? statusKey
    return columns.find((c) => (KEY_BY_LABEL[c.label] ?? '') === alias)?.id ?? ''
  }

  const colorOfStatus = (type: string, statusKey: string): string =>
    STATUS_COLORS[statusKey]
    ?? columns.find((c) => c.id === idx[statusId(type, statusKey)]?.aliasColumnId)?.color
    ?? FALLBACK_COLOR

  // Завершённое на доске не показывается: «финиш» = терминальный статус
  // модели задачи. Список показывает всё.
  const isDone = (t: TaskCard): boolean => isTerminal(idx, t)

  const visible = tasks.filter((t) => {
    const id = colIdOfStatus(t.type, t.statusKey)
    return !isDone(t) && id !== '' && shownIds.has(id)
  })
  const counts: Record<string, number> = {}
  const labelsByCol: Record<string, Set<string>> = {}
  for (const t of visible) {
    const id = colIdOfStatus(t.type, t.statusKey)
    counts[id] = (counts[id] ?? 0) + 1
    const label = idx[statusId(t.type, t.statusKey)]?.label ?? t.statusKey
    ;(labelsByCol[id] ??= new Set<string>()).add(label)
  }
  // в колонке больше одного статуса → карточкам нужен чип этапа и подзаголовки
  const multiStatus: Record<string, boolean> = {}
  for (const [id, labels] of Object.entries(labelsByCol)) multiStatus[id] = labels.size > 1

  const onDragStart = (e: DragStartEvent) => {
    const code = String(e.active.id)
    document.body.classList.add('is-dragging')
    setDragCode(code)
    void api.task(code).then((card) => {
      const ok: Record<string, boolean> = {}
      const bad: Record<string, string> = {}
      for (const to of card.gate?.allowed ?? []) {
        const cid = colIdOfStatus(card.type, to)
        if (cid) ok[cid] = true
      }
      for (const d of card.gate?.denied ?? []) {
        const cid = colIdOfStatus(card.type, d.to)
        if (cid && !ok[cid]) bad[cid] = d.reason
      }
      setAllowedCols(ok)
      const lb = (cid: string) => columns.find((c) => c.id === cid)?.label ?? cid
      const allow = Object.keys(ok).map(lb)
      const deny = Object.entries(bad).map(([cid, r]) => `${lb(cid)}: ${r}`)
      setHint(allow.length
        ? `Разрешено: ${allow.join(', ')}${deny.length ? ` · запреты: ${deny.join(' · ')}` : ''}`
        : deny.join(' · ') || null)
    }).catch(() => {})
  }

  // при перетаскивании раскладка не меняется, а колонка определяется
  // положением курсора (pointerWithin), не пересечением карточки с колонкой
  const endDrag = () => {
    document.body.classList.remove('is-dragging')
    setAllowedCols(null); setDragCode(null); setHint(null)
  }

  const onDragEnd = (e: DragEndEvent) => {
    const code = String(e.active.id)
    const d = e.over?.data.current as { colId?: string; label?: string } | undefined
    endDrag()
    if (!d?.colId) return
    void applyDrop(code, d.colId, d.label ?? '', {
      colOf: colIdOfStatus,
      columnLabelOf: (cid) => columns.find((c) => c.id === cid)?.label ?? cid,
      isTerminalStatus: (type, statusKey) => Boolean(idx[statusId(type, statusKey)]?.terminal),
      reload,
    })
  }

  // сброс заголовка колонки (AH-189): перестановка в shown, каждой
  // сместившейся видимой колонке — PATCH {label, position}. Скрытые фильтром
  // колонки не трогаем: после снятия фильтра порядок детерминирован
  // tie-break sortedColumns (AH-187). Оптимистично: локально сразу; при
  // ошибке — перечитать сервер и человекочитаемый тост (образец :297).
  // endColDrag стоит ПЕРЕД reorder: подсветка исчезает даже при drop мимо.

  // AH-228: начало column-drag — маркер затенения на body (класс отдельный от
  // карточного is-dragging: его эффекты .cell.ok/.over не включаются) и
  // данные для оверлея-копии заголовка.
  const onColDragStart = (e: DragStartEvent) => {
    const colId = String(e.active.id).slice('col:'.length)
    const col = shown.find((c) => c.id === colId)
    if (!col) return
    document.body.classList.add('is-col-dragging')
    setColDelim(null)
    setColDrag({ colId, label: col.label, color: col.color, position: col.position })
  }

  // конец/отмена column-drag: снять маркер и оверлей (ESC и pointercancel
  // приходят сюда через onDragCancel — подсветка не залипает)
  const endColDrag = () => {
    document.body.classList.remove('is-col-dragging')
    setColDrag(null)
    setColDelim(null)
  }

  // делиметр места вставки: сторона от направления dragа (delimiterEdge —
  // чистая функция с юнит-тестом инварианта «drop встанет ровно в делиметр»).
  // onDragOver дёргает dnd-kit только на смене цели (в т.ч. over=null вне
  // доски и над захваченной колонкой) — перерисовка не на каждый pointermove.
  const onColDragOver = (e: DragOverEvent) => {
    const from = String(e.active.id).slice('col:'.length)
    const to = e.over ? String(e.over.id).slice('col:'.length) : null
    setColDelim(delimiterEdge(shown, from, to))
  }

  // AH-228 «болтание»: горизонтальная скорость курсора → CSS-переменная --tilt
  // на оверлее (rotate) и data-tilt для e2e. Слушатель pointermove живёт только
  // пока есть захват; кадры rAF без новых событий тают скорость к нулю —
  // «возвращаясь в горизонталь при остановке». prefers-reduced-motion: reduce
  // отключает наклон совсем (AC-7: drag/drop работает, анимаций нет).
  useEffect(() => {
    if (!colDrag) return
    // читается в каждом кадре: emulateMedia может смениться посреди драга
    const reduce = { get matches(): boolean { return prefersReducedMotion() } }
    let vx = 0
    let lastX: number | null = null
    let lastT = 0
    let fresh = false
    let raf = 0
    const onMove = (e: PointerEvent) => {
      if (lastX != null) {
        vx = smoothVelocity(vx, velocityOf(e.clientX - lastX, Math.max(e.timeStamp - lastT, 1)))
        fresh = true
      }
      lastX = e.clientX
      lastT = e.timeStamp
    }
    const frame = () => {
      if (!fresh) vx = decayVelocity(vx)
      fresh = false
      const tilt = reduce.matches ? 0 : tiltOfVelocity(vx)
      const el = overlayRef.current
      if (el) {
        el.style.setProperty('--tilt', `${tilt}deg`)
        el.dataset.tilt = tiltDir(tilt)
      }
      raf = requestAnimationFrame(frame)
    }
    window.addEventListener('pointermove', onMove)
    raf = requestAnimationFrame(frame)
    return () => {
      window.removeEventListener('pointermove', onMove)
      cancelAnimationFrame(raf)
    }
  }, [colDrag])

  const onColDragEnd = (e: DragEndEvent) => {
    const from = String(e.active.id).slice('col:'.length)
    const to = e.over ? String(e.over.id).slice('col:'.length) : ''
    endColDrag()
    const result = to ? reorderColumns(shown, from, to) : null
    if (!result) return
    const nextPos = new Map(result.columns.map((c) => [c.id, c.position]))
    setColumns((cols) => cols.map((c) => {
      const p = nextPos.get(c.id)
      return p != null && p !== c.position ? { ...c, position: p } : c
    }))
    void Promise.all(result.moved.map((m) =>
      api.updateColumn(m.id, { label: m.label, position: m.position })))
      .then(reloadColumns)
      .catch((err: Error) => {
        reloadColumns()
        toast(err.message, 'bad')
      })
  }

  const typeOrder = typeOrderOf(types)
  const cardLook = (t: TaskCard): CardLook => ({
    statusLabel: idx[statusId(t.type, t.statusKey)]?.label,
    statusColor: colorOfStatus(t.type, t.statusKey),
  })

  const cellsFor = (laneId: string, items: TaskCard[]) => (
    <>
      {shown.map((col) => {
        const bucket = items.filter((t) => colIdOfStatus(t.type, t.statusKey) === col.id).sort(sortCards)
        const multi = Boolean(multiStatus[col.id])
        const groups: StatusGroup<TaskCard>[] = multi
          ? groupByStatus(bucket, idx, typeOrder, (t) => colorOfStatus(t.type, t.statusKey))
          : [{ id: col.id, label: col.label, color: col.color, cards: bucket }]
        return (
          <Cell key={`${laneId}|${col.id}`} laneId={laneId} column={col}
            allowed={Boolean(allowedCols?.[col.id])}
            dragging={Boolean(dragCode)} groups={groups} showChip={multi}
            lookOf={cardLook} />
        )
      })}
      {/* ячейка-заглушка под свёрнутой колонкой — строки сетки не съезжают */}
      {showCollapsed && <div key={`${laneId}|canceled-stub`} className="cell" data-col={canceledId} />}
    </>
  )

  const colHeads = shown.map((col) => {
    const count = counts[col.id] ?? 0
    if (editMode) {
      return (
        <EditColHead key={col.id} col={col} mapped={mapped.has(col.id)}
          delim={colDelim?.colId === col.id ? colDelim.side : undefined}
          onColor={(btn) => openColorPalette(btn, col, reloadColumns)}
          onRename={(label) => label !== col.label &&
            void api.updateColumn(col.id, { label }).then(reloadColumns)}
          onMap={() => setColMapFor(col.label)}
          onDelete={() => {
            if (!window.confirm(`Удалить колонку «${col.label}»? Назначения статусов снимутся.`)) return
            void api.deleteColumn(col.id)
              .then(() => { reloadColumns(); reload() })
              .catch((err: Error) => toast(err.message, 'bad'))
          }} />
      )
    }
    return (
      <div key={col.id} className="col-head" style={{ ['--st' as string]: col.color }}>
        <span className="cdot" /><b>{col.label}</b>
        <span className="n num">{count}</span>
      </div>
    )
  })

  const addColumnGhost = editMode ? (
    <div className="col-head ghost" onClick={() => {
      const label = window.prompt('Название новой колонки')
      if (label?.trim()) void api.createColumn({ label: label.trim() }).then(reloadColumns)
    }}>＋ колонка</div>
  ) : null

  // Свёрнутая колонка «Отменено»: узкий трек справа, клик — side-page
  // со списком всех отменённых проекта (AH-191)
  const collapsedHead = showCollapsed ? (
    <div className="col-collapsed" data-col={canceledId} role="button" tabIndex={0}
      style={{ ['--st' as string]: canceledColor }}
      title="Отменённые задачи — клик открывает список"
      onClick={() => setCanceledOpen(true)}
      onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') setCanceledOpen(true) }}>
      <span className="cc-label">Отменено</span>
      <span className="n num">{canceled.length}</span>
    </div>
  ) : null

  const storyBand = (story: TaskCard, closedKids: number, kidCount: number) => {
    const key = `lane:${story.code}`
    const open = !collapsed[key]
    return (
      <div className="lane-band clickable" title="История движется автоматически по правилам M1–M6"
        style={{ ['--st' as string]: colorOfStatus(story.type, story.statusKey) }}
        onClick={() => openTask(story.code)}>
        <Chev open={open} label={open ? 'Свернуть историю' : 'Развернуть историю'}
          onClick={(e) => { e.stopPropagation(); setCollapsed((c) => ({ ...c, [key]: open })) }} />
        <span className="code">{story.code}</span>
        <span className="t">{story.title}</span>
        <StChip st={story.statusKey} label={idx[statusId(story.type, story.statusKey)]?.label}
          color={colorOfStatus(story.type, story.statusKey)} />
        <span className="kidscnt num">{closedKids}/{kidCount} {plural(kidCount)}</span>
        <span className="fill" />
        <PrioBadge p={story.priority} />
      </div>
    )
  }

  const storyLane = (story: TaskCard) => {
    const kids = tasks.filter((t) => t.storyCode === story.code)
    const closedKids = kids.filter((k) => isClosed(idx, k)).length
    // карточка самой истории живёт в её лейне: раньше история была
    // только полосой-заголовком — перетащить её по статусам flow
    // было нечем (жалоба владельца 03.11.2026, AH-138)
    const open = !collapsed[`lane:${story.code}`]
    return (
      <div key={story.code} className="lane">
        {storyBand(story, closedKids, kids.length)}
        {open && <div className="lane-cells">{cellsFor(story.code, [story, ...kids])}</div>}
      </div>
    )
  }

  // Каждая незавершённая история — своя полоса: карточка истории и её задачи,
  // шеврон сворачивает их разом.
  const stories = visible.filter((t) => t.type === 'story')

  // Задача без истории ИЛИ с историей, которой нет в выдаче (в т.ч. завершённой),
  // — в общей полосе «Без истории». Завершённые задачи на доске не показываются.
  const storyCodes = new Set(stories.map((s) => s.code))
  const loose = visible.filter((t) => t.type !== 'story' && !(t.storyCode && storyCodes.has(t.storyCode)))

  return (
    <>
      {dragCode && hint && <div className="draghint">{hint}</div>}
      <section className="board-wrap">
        <div className={`board-fade board-fade--l${edgeL ? ' show' : ''}`} aria-hidden="true" />
        <div className={`board-fade board-fade--r${edgeR ? ' show' : ''}`} aria-hidden="true" />
        <section className="board-scroll" ref={scrollRef} onScroll={updateEdges} aria-label="Kanban-доска">
        {tasks.length === 0 && (
          <div className="board-empty">По текущему фильтру задач нет — измените фильтр типов или создайте задачу.</div>
        )}
        <DndContext sensors={sensors} collisionDetection={pointerWithin}
          onDragStart={onDragStart} onDragEnd={onDragEnd} onDragCancel={endDrag}>
          <div className={`board-grid ${editMode ? 'editing' : ''}`}
            style={{ gridTemplateColumns: `repeat(${shown.length}, 276px)${showCollapsed ? ' 44px' : ''}` }}>
            {editMode ? (
              // отдельный DndContext колонок (AH-189): draggable внутри читает
              // ближайший InternalContext, поэтому жесты заголовков уходят сюда,
              // а не в контекст карточек; id `col:<columnId>` с префиксом —
              // с id карточек (task.code) не пересекаются. DndContext DOM не
              // рисует (только скрытые live-region) — сетка и порядок детей
              // доски не ломаются; в режиме просмотра контекста нет вообще.
              // AH-228: onDragStart/onDragOver/onDragCancel дают подсветку с
              // затенением (body.is-col-dragging), делиметр и исчезновение
              // оверлея при отмене; DragOverlay — копия заголовка за курсором.
              <DndContext sensors={sensors} collisionDetection={pointerWithin}
                onDragStart={onColDragStart} onDragOver={onColDragOver}
                onDragEnd={onColDragEnd} onDragCancel={endColDrag}>
                {colHeads}
                <DragOverlay dropAnimation={reducedMotion ? null : undefined}
                  className="col-overlay-frame">
                  {colDrag && (
                    <div ref={overlayRef} className="col-overlay" aria-hidden="true"
                      data-col={colDrag.colId} data-tilt="none"
                      style={{ ['--st' as string]: colDrag.color, ['--tilt' as string]: '0deg' }}>
                      <span className="cdot" />
                      <b>{colDrag.label}</b>
                      <span className="colh-key">{colDrag.position}</span>
                    </div>
                  )}
                </DragOverlay>
              </DndContext>
            ) : (
              // свёрнутая «Отменено» — последний элемент строки заголовков (AH-191)
              <>{colHeads}{collapsedHead}</>
            )}
            {addColumnGhost}
            {stories.map(storyLane)}
            {loose.length > 0 && (
              <div className="lane">
                <div className="lane-band" style={{ ['--st' as string]: '#8792a3' }}>
                  {/* невидимый шеврон держит отступ, как у полос историй; задачи вне истории не сворачиваются */}
                  <span className="chev" style={{ visibility: 'hidden' }} />
                  <span className="t" style={{ color: 'var(--text3)' }}>Без истории</span>
                  <span className="kidscnt num">{loose.length} {plural(loose.length)}</span>
                  <span className="fill" />
                </div>
                <div className="lane-cells">{cellsFor('loose', loose)}</div>
              </div>
            )}
          </div>
        </DndContext>
        </section>
      </section>
      {canceledOpen && (
        <>
          <div className="scrim show" onClick={() => setCanceledOpen(false)} />
          {/* side-page отменённых — по образцу TaskDrawer (TaskView.tsx):
              scrim.show + aside.drawer.show, crumb, кнопка закрытия */}
          <aside className="drawer show" aria-label="Отменённые задачи">
            <div className="drawer-head">
              <span className="crumb">Проект · <b>Отменено</b> · {canceled.length} {plural(canceled.length)}</span>
              <span className="sp" />
              <button className="icon-btn" aria-label="Закрыть" onClick={() => setCanceledOpen(false)}>
                <span><XIcon /></span>
              </button>
            </div>
            <div className="drawer-body">
              {canceled.length === 0 ? (
                <div className="canceled-empty">Нет отменённых задач</div>
              ) : (
                <div className="canceled-list">
                  {canceled.map((t) => (
                    <TaskCardView key={t.code} task={t} merged={false}
                      // код в списке side-page ведёт в карточку (hash #<code>):
                      // side-page закрывается первым — двух drawer.show не бывает
                      onOpen={() => { setCanceledOpen(false); openTask(t.code) }}
                      onOpenPage={() => { setCanceledOpen(false); openTask(t.code) }} />
                  ))}
                </div>
              )}
            </div>
          </aside>
        </>
      )}
      {colMapFor && (
        <ColmapPanel columnLabel={colMapFor} columns={columns}
          onClose={() => setColMapFor(null)}
          onAssigned={() => { void reloadStatuses(); reloadColumns(); reload() }} />
      )}
    </>
  )

  function reloadColumns() {
    void api.aliasColumns().then((cols) =>
      setColumns([...cols].sort((a, b) => a.position - b.position)))
  }
}

// Среда дропа — то, что доска собирает из своего состояния (AH-376): карта
// «тип|статус → колонка», подписи колонок, терминальность по реестру статусов
// и перечитывание доски. Вынесено в параметр, чтобы юнит-тесты звали applyDrop
// с изолированными заглушками (tests/undoToast.test.ts)
export interface DropEnv {
  colOf: (type: string, statusKey: string) => string
  columnLabelOf: (cid: string) => string
  isTerminalStatus: (type: string, statusKey: string) => boolean
  reload: () => void
}

// перенос карточки в колонку (ручной DnD доски): выбор ребра из gate, при
// отказе «нужен комментарий» — запрос комментария и повтор. После успеха —
// тост «Вернуть» с ttl 5 c (undoToast, AH-376); он же кладёт запись в
// undo-стек: Ctrl+Z откатывает тот же переход через revert-эндпоинт (AC-4)
export async function applyDrop(code: string, colId: string, columnLabel: string,
  env: DropEnv): Promise<void> {
  const { colOf, reload } = env
  const card = await api.task(code)
  const candidate = card.gate?.allowed.find((to) => colOf(card.type, to) === colId)
  if (!candidate) {
    const denied = card.gate?.denied.find((x) => colOf(card.type, x.to) === colId)
    toast(`Переход запрещён: ${denied?.reason ?? 'нет ребра в эту колонку'}`, 'bad')
    return
  }
  // ручной переход требует комментария «что сделано и почему переводите»
  // (ФТ-FNR15-07): раньше перенос с доски молча разбивался об этот отказ —
  // теперь доска спрашивает комментарий и повторяет переход
  const result = await api.transition(code, candidate).catch(
    async (err: Error & { status?: number }) => {
      if (err.status !== 400 || !/комментарий/i.test(err.message)) throw err
      const comment = window.prompt(`${err.message}:`) ?? ''
      if (!comment.trim()) return { applied: false, reason: 'без комментария переход не выполняется' }
      return api.transition(code, candidate, comment)
    },
  )
  if (!result.applied) {
    // отказ перехода (applied=false) уже отчитался bad-тостом — тоста «Вернуть» нет
    toast(`Переход не применён: ${result.reason}`, 'bad')
  } else if (env.isTerminalStatus(card.type, candidate)) {
    // терминальный статус («Готово»): отката revert-эндпоинтом не предусмотрено —
    // прежний plain-тост без кнопки «Вернуть» и без записи в undo
    toast({ code, text: `: перевод в «${columnLabel}»` }, 'ok')
  } else {
    // прежний статус известен до дропа (card.statusKey) — им тост отвечает
    // «Возвращено в „…"» без повторного чтения карточки
    showUndoToast({
      code,
      columnLabel,
      fromColumnLabel: env.columnLabelOf(colOf(card.type, card.statusKey)),
      reload,
    })
  }
  reload()
}
