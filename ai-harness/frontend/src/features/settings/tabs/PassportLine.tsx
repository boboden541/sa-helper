// Паспорт проверки проекта в строке «Проекты» (СТ FNR-22 UI 5.3): состояние
// «заполнен / не заполнен / ошибка чтения» и что в паспорте описано.

import type { ProjectPassport } from '../../../api/client'

const AUTH: Record<string, string> = { none: 'без входа', form: 'форма входа', token: 'токен' }

export function PassportLine({ passport }: { passport?: ProjectPassport }) {
  if (!passport) return null
  if (passport.state === 'filled') {
    return (
      <div className="muted passport-line" data-testid="passport-line">
        <span className="mini-chip passport-ok">паспорт заполнен</span>
        {' '}стенд: <span className="mono">{passport.start}</span>
        {' · '}вход: {AUTH[passport.auth ?? 'none'] ?? passport.auth}
        {' · '}данные: {passport.seed ? <span className="mono">{passport.seed}</span> : 'без загрузки'}
      </div>
    )
  }
  if (passport.state === 'error') {
    return (
      <div className="muted passport-line" data-testid="passport-line">
        <span className="mini-chip passport-err">паспорт: ошибка чтения</span> {passport.reason}
      </div>
    )
  }
  return (
    <div className="muted passport-line" data-testid="passport-line">
      <span className="mini-chip passport-none">паспорт не заполнен</span>
      {' '}без паспорта (.harness/passport.json) браузерные и визуальные проверки дают «неизвестность»
    </div>
  )
}
