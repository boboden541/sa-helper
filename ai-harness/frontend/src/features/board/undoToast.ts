// Тост «Вернуть» после ручного DnD-перехода (AH-376, история AH-374).
//
// Один механизм отката на два входа (AC-4): и кнопка «Вернуть» в тосте, и
// Ctrl+Z (undo-стек доски) зовут один и тот же бэкенд-эндпоинт
// POST /tasks/{code}/revert-transition — повторный откат бэкенд отклонит
// правилом REVERT, двойного undo не бывает. Прямой api.force из applyDrop
// убран: он записывал статус «в обход» правил и журнала переходов.
//
// Тост одноразовый: закрывается кликом «Вернуть» (revertDrop), Ctrl+Z
// (revertDrop из undo-записи), таймером ttl 5000 и вытесняется тостом
// нового DnD (showUndoToast). Live-обновления доски тостов не создают —
// модуль вызывается только из локального applyDrop доски.

import { api } from '../../api/client'
import { closeToast, toast, type ToastAction } from '../../shared/toast'
import { pushUndo, type UndoEntry } from '../../shared/undo'

export interface UndoDropInput {
  code: string
  /** колонка назначения — текст тоста «Задача переведена в „…"» */
  columnLabel: string
  /** колонка-источник (статус карточки до дропа) — текст «Возвращено в „…"» */
  fromColumnLabel: string
  reload: () => void
}

const TTL_MS = 5000
let activeId: number | null = null

// снять активный тост отката раньше таймера (вытеснение новым DnD, клик)
export function closeUndoToast(): void {
  if (activeId !== null) closeToast(activeId)
  activeId = null
}

// откат DnD через revert-эндпоинт. Успех → тост «Возвращено в „…"» +
// перечитать доску (на ней снова старая колонка); отказ/ошибка сети →
// bad-тост с reason из ответа
export async function revertDrop(input: UndoDropInput): Promise<void> {
  const { code, fromColumnLabel, reload } = input
  closeUndoToast() // одноразовость: закрывается и кликом, и Ctrl+Z
  try {
    const res = await api.revertTransition(code)
    if (res.applied) {
      toast({ code, text: `Возвращено в «${fromColumnLabel}»` }, 'ok')
      reload()
    } else {
      toast(`Откат не применён: ${res.reason ?? 'бэкенд отклонил откат'}`, 'bad')
    }
  } catch (err) {
    toast(`Откат не применён: ${(err as Error).message}`, 'bad')
  }
}

// запись для undo-стека доски: Ctrl+Z идёт через тот же revert-эндпоинт,
// что и кнопка «Вернуть» (AC-4)
export function undoEntryForDrop(input: UndoDropInput): UndoEntry {
  return {
    label: `Перевод ${input.code}`,
    undo: () => revertDrop(input),
  }
}

// тост после успешного ручного DnD: ttl 5000 (дольше дефолтных 4200 — под
// решение «вернуть»), кнопка «Вернуть». Одновременно кладёт запись в
// undo-стек: тост истёк — откат остаётся доступен по Ctrl+Z
export function showUndoToast(input: UndoDropInput): void {
  closeUndoToast() // один активный тост отката: новый DnD вытесняет прежний
  const action: ToastAction = { label: 'Вернуть', run: () => { void revertDrop(input) } }
  // код в самом тексте (а не полем code): «один активный тост» в тестах
  // сверяется по тексту, дублировать код жирным префиксом не нужно
  const t = toast(
    { text: `${input.code}: Задача переведена в «${input.columnLabel}»`, action, ttl: TTL_MS },
    'ok',
  )
  activeId = t.id
  pushUndo(undoEntryForDrop(input))
}
