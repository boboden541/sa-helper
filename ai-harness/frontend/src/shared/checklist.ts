// Чеклисты: текстовый режим `- ~ x + ! ?` и заголовки `#`–`#####` (ФТ-ah-9);
// у `?` (не выполнено) и `x` (неактуален) причина — после « — » (FNR-22 4.1.1)

export type ChecklistStatus = 'todo' | 'in_progress' | 'closed' | 'done' | 'failed' | 'not_done'

export interface ChecklistLine {
  kind: 'heading' | 'item'
  level?: number
  text: string
  status?: ChecklistStatus
  reason?: string
}

export const STATUS_SYMBOL: Record<string, string> = {
  todo: '-', in_progress: '~', closed: 'x', done: '+', failed: '!', not_done: '?',
}
export const SYMBOL_STATUS: Record<string, string> = {
  '-': 'todo', '~': 'in_progress', x: 'closed', '+': 'done', '!': 'failed', '?': 'not_done',
}

export const REASON_STATUSES: readonly string[] = ['not_done', 'closed']
const REASON_SEP = ' — '

function splitReason(text: string, status: string): { text: string; reason?: string } {
  if (!REASON_STATUSES.includes(status)) return { text }
  const at = text.lastIndexOf(REASON_SEP)
  if (at <= 0) return { text }
  const head = text.slice(0, at).trim()
  const tail = text.slice(at + REASON_SEP.length).trim()
  return head && tail ? { text: head, reason: tail } : { text }
}

export function parseChecklist(source: string): ChecklistLine[] {
  return source.split(/\r?\n/).filter((l) => l.trim()).map((line) => {
    const heading = line.match(/^(#{1,5})\s+(.*)$/)
    if (heading) {
      return { kind: 'heading' as const, level: heading[1].length, text: heading[2] }
    }
    // «-» в конце класса символов экранировать не нужно
    const item = line.match(/^\s*([~+x!?-])\s+(.*)$/)
    if (item) {
      const status = SYMBOL_STATUS[item[1]] as ChecklistStatus
      return { kind: 'item' as const, status, ...splitReason(item[2], status) }
    }
    return { kind: 'item' as const, text: line.trim(), status: 'todo' as const }
  })
}

export function serializeChecklist(lines: ChecklistLine[]): string {
  return lines
    .map((l) => {
      if (l.kind === 'heading') return `${'#'.repeat(l.level ?? 1)} ${l.text}`
      const withReason = l.reason && REASON_STATUSES.includes(l.status ?? '')
      return `${STATUS_SYMBOL[l.status ?? 'todo']} ${l.text}${withReason ? `${REASON_SEP}${l.reason}` : ''}`
    })
    .join('\n')
}
