// Глобальная строка поиска в шапке (AH-382, история AH-381). СУЩЕСТВУЮЩИЙ
// .search-инпут топбара (App.tsx:346-351) развит в поле глобального поиска —
// второе поле не заводилось: value/onChange по-прежнему то же состояние App,
// которое кормит «фильтр доски по q» (поведение доски сохранено). Выпадающий
// результат — три группы «Задачи / Отчёты / Комментарии» по контракту
// GET /api/v1/search; клик по любому результату открывает карточку задачи
// через hash-роутинг (navigate('#' + код), store.ts:73-76). Автоскролл к
// комментарию — не в v1.
import { useEffect, useRef } from 'react'
import type { SearchSnippet } from '../../api/client'
import { useGlobalSearch } from './useGlobalSearch'

interface GlobalSearchProps {
  value: string
  onChange: (v: string) => void
  navigate: (hash: string) => void
}

// Подсветка первого вхождения q: у задач сниппета в контракте нет,
// подсвечивается вхождение в заголовке (у отчётов/комментариев — hit бэкенда)
function Highlight({ text, q }: { text: string; q: string }) {
  const at = q === '' ? -1 : text.toLowerCase().indexOf(q.toLowerCase())
  if (at < 0) return <>{text}</>
  return (
    <>
      {text.slice(0, at)}
      <mark>{text.slice(at, at + q.length)}</mark>
      {text.slice(at + q.length)}
    </>
  )
}

// Сниппет из ответа: before/hit/after, hit → <mark>
function SnippetLine({ snippet }: { snippet: SearchSnippet }) {
  return (
    <div className="gs-snippet">
      {snippet.before !== '' && <span>…{snippet.before}</span>}
      <mark>{snippet.hit}</mark>
      {snippet.after !== '' && <span>{snippet.after}…</span>}
    </div>
  )
}

export function GlobalSearch({ value, onChange, navigate }: GlobalSearchProps) {
  const { data, open, close } = useGlobalSearch(value)
  const rootRef = useRef<HTMLLabelElement>(null)
  const q = value.trim()

  // Esc и клик мимо закрывают дропдаун (постановка AH-382 п.6)
  useEffect(() => {
    if (!open) return
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') close() }
    const onDown = (e: MouseEvent) => {
      if (rootRef.current && !rootRef.current.contains(e.target as Node)) close()
    }
    document.addEventListener('keydown', onKey)
    document.addEventListener('mousedown', onDown)
    return () => {
      document.removeEventListener('keydown', onKey)
      document.removeEventListener('mousedown', onDown)
    }
  }, [open, close])

  const openTask = (code: string) => {
    navigate(`#${code}`)
    close()
  }

  const empty = data !== null
    && data.tasks.length === 0 && data.artifacts.length === 0 && data.comments.length === 0

  return (
    <label className="search" ref={rootRef}>
      <svg width="14" height="14" viewBox="0 0 16 16"><circle cx="7" cy="7" r="4.6" fill="none" stroke="currentColor" strokeWidth="1.5"/><path d="M10.5 10.5L14 14" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round"/></svg>
      <input type="search" placeholder="Поиск по задачам, отчётам и комментариям…"
        value={value} onChange={(e) => onChange(e.target.value)} aria-label="Поиск задач" />
      <kbd>поиск</kbd>
      {open && data !== null && (
        <div className="gs-drop">
          {empty ? (
            <div className="gs-empty">Ничего не найдено по „{q}“</div>
          ) : (
            <>
              {data.tasks.length > 0 && (
                <div className="gs-group">
                  <div className="gs-ph">Задачи</div>
                  {data.tasks.map((t) => (
                    <div key={t.code} className="gs-row" data-code={t.code}
                      onClick={() => openTask(t.code)}>
                      <div className="gs-title"><Highlight text={t.title} q={q} /></div>
                      <div className="gs-meta"><span className="code">{t.code}</span> · {t.statusLabel}</div>
                    </div>
                  ))}
                </div>
              )}
              {data.artifacts.length > 0 && (
                <div className="gs-group">
                  <div className="gs-ph">Отчёты</div>
                  {data.artifacts.map((a) => (
                    <div key={`${a.taskCode}/${a.kind}/${a.version}`} className="gs-row"
                      data-code={a.taskCode} onClick={() => openTask(a.taskCode)}>
                      <div className="gs-title">{a.taskTitle}</div>
                      <SnippetLine snippet={a.snippet} />
                      <div className="gs-meta"><span className="code">{a.taskCode}</span> · {a.statusLabel}</div>
                    </div>
                  ))}
                </div>
              )}
              {data.comments.length > 0 && (
                <div className="gs-group">
                  <div className="gs-ph">Комментарии</div>
                  {data.comments.map((c, i) => (
                    <div key={`${c.taskCode}/${c.createdAt}/${i}`} className="gs-row"
                      data-code={c.taskCode} onClick={() => openTask(c.taskCode)}>
                      <div className="gs-title">
                        {c.author}
                        {c.authorType === 'agent' && <span className="gs-agent">агент</span>}
                      </div>
                      <SnippetLine snippet={c.snippet} />
                      <div className="gs-meta"><span className="code">{c.taskCode}</span> · {c.statusLabel}</div>
                    </div>
                  ))}
                </div>
              )}
            </>
          )}
        </div>
      )}
    </label>
  )
}
