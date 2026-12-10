// Slug-ключи статусов flow (решение владельца 09.12.2026 «не new_status_10»):
// пока статус не сохранён (ключ-плейсхолдер new_status_N), ключ выводится
// из названия транслитерацией. Опубликованный ключ неизменяем — на него
// смотрят задачи, переходы и гейты.

export function isPlaceholderKey(key: string): boolean {
  return /^new_status_\d+$/.test(key)
}

const RU: Record<string, string> = {
  а: 'a', б: 'b', в: 'v', г: 'g', д: 'd', е: 'e', ё: 'yo', ж: 'zh', з: 'z',
  и: 'i', й: 'y', к: 'k', л: 'l', м: 'm', н: 'n', о: 'o', п: 'p', р: 'r',
  с: 's', т: 't', у: 'u', ф: 'f', х: 'h', ц: 'ts', ч: 'ch', ш: 'sh',
  щ: 'sch', ъ: '', ы: 'y', ь: '', э: 'e', ю: 'yu', я: 'ya',
}

export function slugifyStatus(label: string): string {
  const lowered = (label || '').trim().toLowerCase()
  let out = ''
  for (const ch of lowered) out += RU[ch] ?? ch
  out = out
    .replace(/[^a-z0-9]+/g, '_')
    .replace(/_{2,}/g, '_')
    .replace(/^_+|_+$/g, '')
  return out
}

export function uniqueSlug(slug: string, existingKeys: string[]): string {
  const taken = new Set(existingKeys)
  const base = slug || 'status'
  if (!taken.has(base)) return base
  let i = 2
  while (taken.has(`${base}_${i}`)) i++
  return `${base}_${i}`
}

export function renameStatusKey<
  S extends { key: string },
  T2 extends { from: string; to: string },
  D extends { statuses: S[]; transitions: T2[] },
>(d: D, oldKey: string, newKey: string): D {
  const remap = (k: string) => (k === oldKey ? newKey : k)
  return {
    ...d,
    statuses: d.statuses.map((s) => (s.key === oldKey ? { ...s, key: newKey } : s)),
    transitions: d.transitions.map((t) => ({ ...t, from: remap(t.from), to: remap(t.to) })),
  }
}
