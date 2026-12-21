// Рендер тостов (AH-376). Раньше блок жил в App.tsx — вынесен в shared, чтобы
// юнит-тесты проверяли продакшен-разметку (кнопка действия «Вернуть» после
// DnD), не поднимая всё приложение. Данные и подписка — shared/toast.ts.

import { useEffect, useState } from 'react'
import { currentToasts, subscribeToasts, type Toast } from './toast'

export function Toasts() {
  const [, force] = useState(0)
  useEffect(() => subscribeToasts(() => force((n) => n + 1)), [])
  return (
    <div className="toasts">
      {currentToasts().map((t) => (
        <div key={t.id} className={`toast ${t.kind}`}>
          {t.code && <b>{t.code}</b>}{t.text}
          {t.action && (
            <button type="button" className="toast-act" onClick={t.action.run}>
              {t.action.label}
            </button>
          )}
        </div>
      ))}
    </div>
  )
}
