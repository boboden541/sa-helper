// Vitest: чистая модель логов прогона (FNR-21 FR-8.2):
// ANSI-очистка, парная группировка tool + tool_result, diff для Edit, summary.

import { describe, expect, it } from 'vitest'

import {
  computeLineDiff,
  groupLogLines,
  isResultError,
  stripAnsi,
  summarizeToolCall,
  toolLabel,
} from '../features/task-card/runLogModel'
import type { LogLine } from '../features/task-card/runLogModel'

const AT = '2026-10-30T07:00:10Z'

describe('stripAnsi', () => {
  it('убирает SGR-цвета и OSC-последовательности', () => {
    expect(stripAnsi('\x1b[32mPASS\x1b[0m \x1b[1;31mFAIL\x1b[0m')).toBe('PASS FAIL')
    expect(stripAnsi('\x1b]0;title\x07ok')).toBe('ok')
  })
})

describe('groupLogLines', () => {
  it('связывает tool и tool_result по tool_use_id даже с промежуточными событиями', () => {
    const lines: LogLine[] = [
      { seq: 1, kind: 'thinking', text: 'Проверю тесты', data: null, at: AT },
      {
        seq: 2,
        kind: 'tool',
        text: 'Bash',
        data: { tool: 'Bash', tool_use_id: 'tu_1', input: { command: 'pytest -q' } },
        at: AT,
      },
      {
        seq: 3,
        kind: 'tool',
        text: 'Read',
        data: { tool: 'Read', tool_use_id: 'tu_2', input: { file_path: 'src/app.py' } },
        at: AT,
      },
      {
        seq: 4,
        kind: 'tool_result',
        text: 'def main(): pass',
        data: { tool_use_id: 'tu_2', is_error: false },
        at: AT,
      },
      {
        seq: 5,
        kind: 'tool_result',
        text: '10 passed',
        data: { tool_use_id: 'tu_1', is_error: false },
        at: AT,
      },
    ]
    const entries = groupLogLines(lines)
    expect(entries).toHaveLength(3)
    expect(entries[0].category).toBe('thought')
    expect(entries[1].category).toBe('tool')
    expect(entries[1].result?.text).toBe('10 passed')
    expect(entries[2].category).toBe('tool')
    expect(entries[2].result?.text).toBe('def main(): pass')
  })

  it('legacy fallback: связывает соседние tool и tool_result без tool_use_id', () => {
    const lines: LogLine[] = [
      { seq: 1, kind: 'tool', text: 'Bash', data: { tool: 'Bash', input: { command: 'ls' } }, at: AT },
      { seq: 2, kind: 'tool_result', text: 'file.txt', data: null, at: AT },
    ]
    const entries = groupLogLines(lines)
    expect(entries).toHaveLength(1)
    expect(entries[0].result?.text).toBe('file.txt')
  })
})

describe('computeLineDiff / summarizeToolCall / toolLabel', () => {
  it('строит построчный diff (ctx, del, add)', () => {
    const diff = computeLineDiff('a\nb\nc', 'a\nb2\nc\nd')
    expect(diff.map((d) => `${d.kind}:${d.text}`)).toEqual([
      'ctx:a',
      'del:b',
      'del:c',
      'add:b2',
      'add:c',
      'add:d',
    ])
  })

  it('формирует читаемое summary и подпись MCP-инструмента', () => {
    expect(toolLabel('mcp__harness__ask_person')).toContain('ask_person')
    expect(summarizeToolCall('Bash', { command: 'npm run build' })).toBe('$ npm run build')
    expect(summarizeToolCall('Edit', { file_path: '/repo/src/a.ts' })).toBe('/repo/src/a.ts')
    expect(summarizeToolCall('Grep', { pattern: 'TODO', path: 'backend/' })).toBe('/TODO/ в backend/')
  })

  it('распознаёт ошибочный tool_result', () => {
    expect(isResultError({ seq: 1, kind: 'tool_result', text: 'ok', data: { is_error: true }, at: AT })).toBe(true)
    expect(isResultError({ seq: 2, kind: 'tool_result', text: 'Exit code 1\nboom', data: null, at: AT })).toBe(true)
    expect(isResultError({ seq: 3, kind: 'tool_result', text: '5 passed', data: null, at: AT })).toBe(false)
  })
})
