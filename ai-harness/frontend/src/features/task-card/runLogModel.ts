// Чистая модель живого лога прогона (FNR-21 FR-8.2):
// группировка пар tool + tool_result по tool_use_id, очистка ANSI,
// компактный дифф для Edit, категории фильтрации и короткие подписи инструментов.

export interface LogLine {
  seq: number
  kind: string
  text: string | null
  data?: Record<string, unknown> | null
  at: string
}

export type LogCategory = 'thought' | 'tool' | 'check' | 'policy' | 'meta'

export interface GroupedEntry {
  key: string
  category: LogCategory
  line: LogLine
  result?: LogLine
  isError: boolean
}

export interface DiffLine {
  kind: 'ctx' | 'del' | 'add'
  text: string
}

// Вычищает ANSI-последовательности (цвета pytest/ruff/npm и OSC) из терминального вывода
const ANSI_RE = new RegExp(String.raw`\x1b\[[0-9;?]*[a-zA-Z]|\x1b\][^\x07]*\x07`, 'g')

export function stripAnsi(text: string): string {
  return (text || '').replace(ANSI_RE, '')
}

export function categoryOf(kind: string): LogCategory {
  if (kind === 'thinking' || kind === 'report') return 'thought'
  if (kind === 'tool' || kind === 'tool_result') return 'tool'
  if (kind === 'check' || kind === 'checklist' || kind === 'create_tasks' || kind === 'resource') return 'check'
  if (kind === 'policy' || kind === 'question' || kind === 'answer' || kind === 'stop') return 'policy'
  return 'meta'
}

export function isResultError(res?: LogLine): boolean {
  if (!res) return false
  if (res.data?.is_error === true) return true
  const t = res.text ?? ''
  return (
    t.includes('PreToolUse:')
    || t.includes('hook error')
    || t.startsWith('Error:')
    || /^Exit code [1-9]\d*/m.test(t)
  )
}

/** Склеивает tool и его tool_result в одну карточку (сначала по tool_use_id,
 * при его отсутствии в старых логах — со следующим смежным tool_result). */
export function groupLogLines(lines: LogLine[]): GroupedEntry[] {
  const byToolId = new Map<string, number>()
  const entries: GroupedEntry[] = []
  let lastUnpairedToolIdx = -1

  for (const line of lines) {
    if (line.kind === 'tool') {
      const idx = entries.length
      const tuid = typeof line.data?.tool_use_id === 'string' ? line.data.tool_use_id : ''
      entries.push({
        key: `t-${line.seq}`,
        category: 'tool',
        line,
        isError: false,
      })
      if (tuid) byToolId.set(tuid, idx)
      lastUnpairedToolIdx = idx
      continue
    }
    if (line.kind === 'tool_result') {
      const tuid = typeof line.data?.tool_use_id === 'string' ? line.data.tool_use_id : ''
      let targetIdx = tuid ? byToolId.get(tuid) : undefined
      if (targetIdx === undefined && lastUnpairedToolIdx >= 0 && !entries[lastUnpairedToolIdx].result) {
        targetIdx = lastUnpairedToolIdx
      }
      if (targetIdx !== undefined && !entries[targetIdx].result) {
        entries[targetIdx].result = line
        entries[targetIdx].isError = isResultError(line)
        if (targetIdx === lastUnpairedToolIdx) lastUnpairedToolIdx = -1
        continue
      }
      entries.push({
        key: `r-${line.seq}`,
        category: 'tool',
        line,
        isError: isResultError(line),
      })
      continue
    }
    lastUnpairedToolIdx = -1
    entries.push({
      key: `l-${line.seq}`,
      category: categoryOf(line.kind),
      line,
      isError: line.kind === 'policy' && (line.text ?? '').includes('отклонена'),
    })
  }
  return entries
}

const MCP_LABELS: Record<string, string> = {
  mcp__harness__harness_check: 'harness_check · программные проверки',
  mcp__harness__verify_claims: 'verify_claims · проверка ссылок',
  mcp__harness__ask_person: 'ask_person · вопрос человеку',
  mcp__harness__create_tasks: 'create_tasks · создание подзадач',
  mcp__harness__resource_register: 'resource_register · реестр ресурсов',
  mcp__harness__checklist_sync: 'checklist_sync · живой чеклист',
  mcp__harness__submit_report: 'submit_report · сдача отчёта',
}

export function toolLabel(name: string): string {
  return MCP_LABELS[name] ?? name
}

export function summarizeToolCall(name: string, input: Record<string, unknown> | undefined): string {
  if (!input) return ''
  if (name === 'Bash') {
    const cmd = String(input.command ?? '').trim().split('\n')[0]
    return cmd ? `$ ${cmd.slice(0, 140)}` : ''
  }
  if (name === 'Read' || name === 'Edit' || name === 'Write') {
    const p = String(input.file_path ?? input.path ?? '')
    const off = input.offset ? `:${input.offset}` : ''
    const lim = input.limit ? `+${input.limit}` : ''
    return p ? `${p}${off}${lim}` : ''
  }
  if (name === 'Grep') {
    const pat = String(input.pattern ?? '')
    const p = input.path ? ` в ${String(input.path)}` : ''
    return pat ? `/${pat}/${p}` : ''
  }
  if (name === 'Glob') {
    return String(input.pattern ?? '')
  }
  if (name === 'Skill') {
    const sk = String(input.skill ?? input.name ?? '')
    return sk ? `/${sk}` : ''
  }
  if (name === 'mcp__harness__resource_register') {
    return [input.kind, input.ref].filter(Boolean).join(' ')
  }
  if (name === 'mcp__harness__ask_person') {
    return String(input.question ?? '').slice(0, 120)
  }
  const first = Object.entries(input)[0]
  return first ? `${first[0]}=${String(first[1]).slice(0, 100)}` : ''
}

/** Простой построчный дифф для карточки Edit (общий префикс/суффикс + изменённая середина). */
export function computeLineDiff(oldStr: string, newStr: string): DiffLine[] {
  const a = oldStr.split('\n')
  const b = newStr.split('\n')
  let prefix = 0
  while (prefix < a.length && prefix < b.length && a[prefix] === b[prefix]) prefix += 1
  let suffix = 0
  while (
    suffix < a.length - prefix
    && suffix < b.length - prefix
    && a[a.length - 1 - suffix] === b[b.length - 1 - suffix]
  ) {
    suffix += 1
  }
  const out: DiffLine[] = []
  const lead = a.slice(Math.max(0, prefix - 2), prefix)
  for (const line of lead) out.push({ kind: 'ctx', text: line })
  for (let i = prefix; i < a.length - suffix; i += 1) out.push({ kind: 'del', text: a[i] })
  for (let i = prefix; i < b.length - suffix; i += 1) out.push({ kind: 'add', text: b[i] })
  const tail = a.slice(a.length - suffix, a.length - suffix + 2)
  for (const line of tail) out.push({ kind: 'ctx', text: line })
  return out
}
