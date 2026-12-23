// Хук глобального поиска (AH-382, история AH-381): запрос с 2 символов,
// debounce 300 мс, seq-паттерн reload в App.tsx:128-158 — устаревший ответ,
// пришедший позже свежего, выдачу не перезаписывает. Ошибка сети — тихий
// bad-тост (образец App.tsx:98), поле остаётся рабочим: состояние ввода
// живёт в App и хуком не трогается.
import { useCallback, useEffect, useRef, useState } from 'react'
import { api, type SearchResponse } from '../../api/client'
import { toast } from '../../shared/toast'

const DEBOUNCE_MS = 300
const MIN_CHARS = 2

export interface GlobalSearchState {
  // последний ответ, относящийся к текущему запросу; null — запроса ещё не было
  data: SearchResponse | null
  // дропдаун открыт; закрывается Esc/кликом мимо/кликом по результату
  open: boolean
  close: () => void
}

export function useGlobalSearch(query: string): GlobalSearchState {
  const [data, setData] = useState<SearchResponse | null>(null)
  const [open, setOpen] = useState(false)
  const seq = useRef(0)
  const trimmed = query.trim()

  useEffect(() => {
    // короче 2 символов — запроса нет; летящий запрос инвалидируется,
    // выдача и дропдаун убираются
    if (trimmed.length < MIN_CHARS) {
      seq.current += 1
      setData(null)
      setOpen(false)
      return
    }
    const timer = setTimeout(() => {
      const fired = ++seq.current
      void api.search(trimmed).then((r) => {
        if (seq.current !== fired) return // устаревший ответ — мимо выдачи
        setData(r)
        setOpen(true)
      }).catch((err: Error) => {
        if (seq.current !== fired) return
        toast(err.message, 'bad')
      })
    }, DEBOUNCE_MS)
    return () => clearTimeout(timer)
  }, [trimmed])

  const close = useCallback(() => setOpen(false), [])
  return { data, open, close }
}
