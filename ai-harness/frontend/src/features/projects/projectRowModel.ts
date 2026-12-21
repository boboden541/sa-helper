// Модель строки проекта боковой панели (AH-295, СТ FNR_17 §5.2.1).
// Чистые функции без React (образец boardModel.ts): слияние двух источников
// по mnemonic (dossier §5 п.2) и сборка подсказок строки. Список строк —
// GET /api/v1/projects (имена, счётчики, мета паузы, путь), живое состояние —
// раздел projects потока /activity/stream и GET /pipeline-status (приоритет
// живого источника для paused/stopping/pathCheckedAt).

import type { ProjectConveyorState, ProjectInfo } from '../../api/client'

export type ProjectRecord = ProjectInfo
export type ProjectLive = ProjectConveyorState

// слитая строка — всё, что нужно значкам, кнопке паузы и подсказке
export interface ProjectRowData {
  id: string
  mnemonic: string
  name: string
  isArchived: boolean
  openCount: number
  paused: boolean
  pausedAt: string | null
  pausedBy: string | null
  pauseReason: string | null
  pathStatus: string | null
  pathDetail: string | null
  pathCheckedAt: string | null
  stopping: boolean
  // форма правки во вкладке «Проекты» (AH-301) — проходят сквозь слияние
  path?: string
  baseBranch?: string
  description?: string | null
  commandPolicyMode?: string
}

export function mergeProjectStates(
  records: ProjectRecord[], live: ProjectLive[],
): ProjectRowData[] {
  const byMn = new Map(live.map((x) => [x.mnemonic, x]))
  return records.map((r) => {
    const lv = byMn.get(r.mnemonic)
    return {
      id: r.id,
      mnemonic: r.mnemonic,
      name: r.name,
      isArchived: Boolean(r.isArchived),
      openCount: r.openCount ?? 0,
      // живой источник приоритетен; пока его нет — данные списка
      paused: lv ? Boolean(lv.paused) : Boolean(r.isPaused),
      pausedAt: r.pausedAt ?? null,
      pausedBy: r.pausedBy ?? null,
      pauseReason: r.pauseReason ?? null,
      pathStatus: lv ? lv.pathStatus : (r.pathStatus ?? null),
      pathDetail: lv ? (lv.pathDetail ?? null) : (r.pathDetail ?? null),
      pathCheckedAt: lv ? (lv.pathCheckedAt ?? null) : null,
      stopping: lv ? Boolean(lv.stopping) : false,
      path: r.path,
      baseBranch: r.baseBranch,
      description: r.description ?? null,
      commandPolicyMode: r.commandPolicyMode ?? '',
    }
  })
}

/** Путь недоступен (missing|readonly) — значок ⚠; unknown — только подсказка. */
export function pathUnavailable(row: ProjectRowData): boolean {
  return row.pathStatus === 'missing' || row.pathStatus === 'readonly'
}

/** «12.12.2026, 14:03» локальное время; пусто/битое — «—» (автор мог быть удалён). */
export function fmtWhen(iso: string | null | undefined): string {
  if (!iso) return '—'
  const d = new Date(iso)
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString('ru-RU')
}

/** Подсказка значка ⚠: деталь + когда проверено (dossier §5 п.6). */
export function pathTooltip(row: ProjectRowData): string {
  return `${row.pathDetail || 'Путь недоступен'} · проверено ${fmtWhen(row.pathCheckedAt)}`
}

/** Подсказка строки (title, AC-5.2.1.2): выбор проекта, пауза (время, автор,
 * причина), состояние пути, идущая остановка. */
export function projectRowTitle(row: ProjectRowData, active: boolean): string {
  const lines: string[] = [active ? 'Показаны все проекты' : `Доска проекта ${row.name}`]
  if (row.paused) {
    lines.push(
      `Пауза с ${fmtWhen(row.pausedAt)} · автор: ${row.pausedBy || '—'} · `
      + `${row.pauseReason || 'причина не указана'}`,
    )
  }
  if (row.pathStatus === 'unknown') lines.push('Путь ещё не проверен')
  else if (pathUnavailable(row)) lines.push(`Путь недоступен: ${pathTooltip(row)}`)
  if (row.stopping) lines.push('Идёт остановка прогонов')
  return lines.join('\n')
}

/** Живые срезы сравниваются по содержимому: тик потока (каждые 2 с) не должен
 * перерисовывать строки без изменений и дёргать рефреш /projects. */
export function sameProjectStates(a: ProjectLive[], b: ProjectLive[]): boolean {
  return JSON.stringify(a) === JSON.stringify(b)
}
