// «Ждут вас» в шапке (0040; прототип app.js — pill need + меню inbox): счётчик
// задач, где конвейеру нужен человек, — решение по остановке, вопрос агента,
// блок без решения. Пункт меню открывает карточку с блоком «Ждёт вас».

import { useEffect, useRef, useState } from 'react'
import { api, type WaitingItem } from '../../api/client'

const POLL_MS = 20_000

const KIND_LABEL: Record<WaitingItem['kind'], string> = {
  decision: 'нужно решение',
  question: 'вопрос агента',
  command: 'разрешение на команду',
  blocked: 'заблокирована',
}

export function WaitingPill({ navigate }: { navigate: (hash: string) => void }) {
  const [items, setItems] = useState<WaitingItem[]>([])
  const [open, setOpen] = useState(false)
  const wrap = useRef<HTMLDivElement>(null)

  useEffect(() => {
    if (!open) return
    const onDown = (e: MouseEvent) => {
      if (wrap.current && !wrap.current.contains(e.target as Node)) setOpen(false)
    }
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') setOpen(false) }
    document.addEventListener('mousedown', onDown)
    document.addEventListener('keydown', onKey)
    return () => { document.removeEventListener('mousedown', onDown); document.removeEventListener('keydown', onKey) }
  }, [open])

  useEffect(() => {
    let alive = true
    const load = () => {
      void api.waiting()
        .then((r) => { if (alive) setItems(r.items) })
        .catch(() => { /* шапка не падает из-за ленты */ })
    }
    load()
    const timer = window.setInterval(load, POLL_MS)
    const onHash = () => load()
    window.addEventListener('hashchange', onHash)
    return () => { alive = false; window.clearInterval(timer); window.removeEventListener('hashchange', onHash) }
  }, [])

  return (
    <div className="waiting-pill-wrap" ref={wrap}>
      <button type="button" className={`waiting-pill${items.length ? ' need' : ''}`}
        aria-expanded={open} onClick={() => setOpen((v) => !v)}>
        {items.length ? <>Ждут вас <span className="cnt">{items.length}</span></> : 'Ничего не ждёт вас'}
      </button>
      {open && (
        <div className="waiting-menu" role="menu" aria-label="Ждут вас">
          {items.length === 0 && <div className="waiting-empty">Ничего — конвейер справляется сам</div>}
          {items.map((it) => (
            <button key={it.code} type="button" role="menuitem" className="waiting-item"
              onClick={() => { setOpen(false); navigate(`#${it.code}`) }}>
              <span className="wi-head">
                <span className="dot" />
                <b>{it.code}</b>
                <span className="wi-kind">{KIND_LABEL[it.kind]}</span>
              </span>
              <span className="wi-title">{it.title}</span>
              {it.line && <span className="wi-line">{it.line}</span>}
            </button>
          ))}
        </div>
      )}
    </div>
  )
}
