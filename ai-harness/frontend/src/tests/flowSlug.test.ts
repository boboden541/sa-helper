import { describe, expect, it } from 'vitest'
import { isPlaceholderKey, renameStatusKey, slugifyStatus, uniqueSlug } from '../features/settings/flowSlug'

describe('slugifyStatus', () => {
  it('транслитерирует русское название', () => {
    expect(slugifyStatus('Завершено')).toBe('zaversheno')
    expect(slugifyStatus('На тестировании')).toBe('na_testirovanii')
    expect(slugifyStatus('Ёлка-Ёж')).toBe('yolka_yozh')
  })

  it('чистит мусор и схлопывает разделители', () => {
    expect(slugifyStatus('  Готово!  ')).toBe('gotovo')
    expect(slugifyStatus('Тест  /  статус (v2)')).toBe('test_status_v2')
  })

  it('пустой/не-буквенный label — пустой slug', () => {
    expect(slugifyStatus('')).toBe('')
    expect(slugifyStatus(' — ')).toBe('')
  })
})

describe('uniqueSlug', () => {
  it('не коллизирует с существующими ключами', () => {
    expect(uniqueSlug('zaversheno', ['done', 'in_progress'])).toBe('zaversheno')
    expect(uniqueSlug('zaversheno', ['done', 'zaversheno'])).toBe('zaversheno_2')
    expect(uniqueSlug('zaversheno', ['zaversheno', 'zaversheno_2'])).toBe('zaversheno_3')
    expect(uniqueSlug('', ['status_2'])).toBe('status')
    expect(uniqueSlug('', ['status', 'status_2'])).toBe('status_3')
  })
})

describe('renameStatusKey', () => {
  const draft = {
    statuses: [
      { key: 'new_status_10', label: 'Завершено' },
      { key: 'done', label: 'Готово' },
    ],
    transitions: [
      { from: 'done', to: 'new_status_10', runner: 'human' },
      { from: 'in_testing', to: 'done', runner: 'agent' },
    ],
  }

  it('ремапит статус и оба конца перехода', () => {
    const next = renameStatusKey(draft, 'new_status_10', 'zaversheno')
    expect(next.statuses[0].key).toBe('zaversheno')
    expect(next.transitions[0]).toEqual({ from: 'done', to: 'zaversheno', runner: 'human' })
    expect(next.transitions[1]).toEqual({ from: 'in_testing', to: 'done', runner: 'agent' })
  })

  it('чужие статусы не трогает', () => {
    const next = renameStatusKey(draft, 'done', 'xxx')
    expect(next.statuses.map((s) => s.key)).toEqual(['new_status_10', 'xxx'])
    // переименование done: оба конца ребра done→new_status_10 ремапятся
    expect(next.transitions[0]).toEqual({ from: 'xxx', to: 'new_status_10', runner: 'human' })
    expect(next.transitions[1]).toEqual({ from: 'in_testing', to: 'xxx', runner: 'agent' })
  })
})

describe('isPlaceholderKey', () => {
  it('распознаёт плейсхолдеры редактора', () => {
    expect(isPlaceholderKey('new_status_10')).toBe(true)
    expect(isPlaceholderKey('new_status_2')).toBe(true)
    expect(isPlaceholderKey('zaversheno')).toBe(false)
    expect(isPlaceholderKey('done')).toBe(false)
    expect(isPlaceholderKey('new_status_x')).toBe(false)
  })
})
