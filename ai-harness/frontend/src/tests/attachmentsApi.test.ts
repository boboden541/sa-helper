// Vitest: клиент вложений шлёт свой заголовок трекера (CSRF-защита бэкенда)
// и не ставит Content-Type JSON на multipart-загрузку.

import { afterEach, describe, expect, it, vi } from 'vitest'
import { attachmentsApi, draftError } from '../api/attachments'

afterEach(() => { vi.unstubAllGlobals() })

function stubFetch() {
  const calls: { url: string; init: RequestInit }[] = []
  vi.stubGlobal('fetch', async (url: string, init: RequestInit) => {
    calls.push({ url, init })
    return new Response(JSON.stringify({ ok: true }), { status: 200, headers: { 'Content-Type': 'application/json' } })
  })
  return calls
}

describe('attachmentsApi (СТ FNR-22 4.3.1)', () => {
  it('json_and_upload_send_tracker_header', async () => {
    const calls = stubFetch()
    await attachmentsApi.addPath('AH-1', { name: 'p', description: 'Прототип экранов', sourcePath: '/x' })
    await attachmentsApi.upload('AH-1', { name: 's', description: 'Техническое задание', file: new File(['x'], 's.pdf') })
    const [json, form] = calls.map((c) => c.init.headers as Record<string, string>)
    expect(json['X-Harness-Request']).toBe('1')
    expect(json['Content-Type']).toBe('application/json')
    expect(form['X-Harness-Request']).toBe('1')
    expect(form['Content-Type']).toBeUndefined()
  })

  it('draft_error_mirrors_backend_rules', () => {
    const base = { mode: 'path' as const, name: 'proto-1', description: 'Прототип экранов', sourcePath: '/x', includeMask: '', isReference: false, file: null }
    expect(draftError(base)).toBeNull()
    expect(draftError({ ...base, name: '-x' })).toContain('латиница')
    expect(draftError({ ...base, description: 'кратко' })).toContain('10 символов')
    expect(draftError({ ...base, mode: 'upload' })).toBe('выберите файл')
  })
})
