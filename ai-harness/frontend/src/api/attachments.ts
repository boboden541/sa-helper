// Вложения задачи (СТ FNR-22 4.3.1, 5.5): файлы и пути на устройстве вне git,
// версии в хранилище конвейера. Отдельный модуль: загрузка идёт multipart,
// а общий request() клиента всегда ставит Content-Type JSON.

export type Readability = 'full' | 'partial' | 'none'

export interface Attachment {
  name: string
  description: string
  sourceKind: 'upload' | 'path'
  sourcePath: string | null
  includeMask: string[] | null
  isReference: boolean
  readability: Readability
  readabilityCounts: Record<Readability, number>
  isFolder: boolean
  files: string[]
  derived: string[]
  version: number | null
  versionAt: string | null
  sizeBytes: number | null
  storedPath: string | null
  inheritedFrom: string | null
  sourceAvailable: boolean
  warning: string | null
}

export interface PathCheck {
  ok: boolean
  path: string
  isFolder: boolean
  files: number
  sizeBytes: number
  readability: Readability
  readabilityCounts: Record<Readability, number>
}

export interface VersionFiles {
  files: { path: string; size: number; readability: Readability | null }[]
  derived: string[]
}

export interface AttachmentDraft {
  mode: 'upload' | 'path'
  name: string
  description: string
  sourcePath: string
  includeMask: string
  isReference: boolean
  file: File | null
}

async function call<T>(path: string, init: RequestInit = {}): Promise<T> {
  const json = typeof init.body === 'string'
  const res = await fetch(path, {
    credentials: 'same-origin',
    ...init,
    headers: json ? { 'Content-Type': 'application/json' } : undefined,
  })
  if (!res.ok) {
    const body = await res.json().catch(() => ({}))
    const err = new Error(body.message || `HTTP ${res.status}`) as Error & { tech?: string; status?: number }
    err.tech = body.techDetail
    err.status = res.status
    throw err
  }
  if (res.status === 204) return undefined as T
  return res.json() as Promise<T>
}

export function parseMask(raw: string): string[] | undefined {
  const items = raw.split(/[\n,]+/).map((s) => s.trim()).filter(Boolean)
  return items.length ? items : undefined
}

const base = (code: string) => `/api/v1/tasks/${code}/attachments`
const one = (code: string, name: string) => `${base(code)}/${encodeURIComponent(name)}`

export const attachmentsApi = {
  list: (code: string) => call<{ items: Attachment[] }>(base(code)),
  addPath: (code: string, body: { name: string; description: string; sourcePath: string; includeMask?: string[]; isReference?: boolean }) =>
    call<Attachment>(base(code), { method: 'POST', body: JSON.stringify(body) }),
  upload: (code: string, body: { name: string; description: string; isReference?: boolean; file: File }) => {
    const form = new FormData()
    form.append('name', body.name)
    form.append('description', body.description)
    form.append('isReference', body.isReference ? 'true' : 'false')
    form.append('file', body.file, body.file.name)
    return call<Attachment>(base(code), { method: 'POST', body: form })
  },
  // черновик формы → нужный вызов (карточка и диалог создания)
  addDraft: (code: string, d: AttachmentDraft) =>
    d.mode === 'upload' && d.file
      ? attachmentsApi.upload(code, { name: d.name, description: d.description, isReference: d.isReference, file: d.file })
      : attachmentsApi.addPath(code, {
          name: d.name, description: d.description, sourcePath: d.sourcePath.trim(),
          includeMask: parseMask(d.includeMask), isReference: d.isReference,
        }),
  patch: (code: string, name: string, body: { description?: string; isReference?: boolean; includeMask?: string[] | null }) =>
    call<Attachment>(one(code, name), { method: 'PATCH', body: JSON.stringify(body) }),
  refresh: (code: string, name: string, file?: File) => {
    if (!file) return call<Attachment>(`${one(code, name)}/refresh`, { method: 'POST', body: '{}' })
    const form = new FormData()
    form.append('file', file, file.name)
    return call<Attachment>(`${one(code, name)}/refresh`, { method: 'POST', body: form })
  },
  remove: (code: string, name: string) => call<void>(one(code, name), { method: 'DELETE' }),
  files: (code: string, name: string, version: number) =>
    call<VersionFiles>(`${one(code, name)}/versions/${version}/file`),
  fileUrl: (code: string, name: string, version: number, path?: string) =>
    `${one(code, name)}/versions/${version}/file${path ? `?path=${encodeURIComponent(path)}` : ''}`,
  check: (sourcePath: string, includeMask?: string[]) =>
    call<PathCheck>('/api/v1/attachments/check', { method: 'POST', body: JSON.stringify({ sourcePath, includeMask }) }),
}
