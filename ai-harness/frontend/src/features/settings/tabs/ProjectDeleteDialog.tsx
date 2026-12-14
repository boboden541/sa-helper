// Диалог удаления проекта (AH-301, СТ FNR_17 §5.4.1; макет утверждён владельцем
// 13.12.2026 — риск R-08): открывается СРАЗУ по клику «Удалить» (НФТ-1 ≤300 мс),
// предпросмотр догружается внутри («загрузка…», кнопка подтверждения недоступна
// до данных). Состав по СТ 5.4.1.2 п.3: название и мнемоника → масштаб (7 чисел
// 4.7.2) → межпроектные связи по 4 группам + обязательный отдельный переключатель
// → предупреждение о необратимости («папка на диске и ветки task/<код> не
// удаляются») → поле мнемоники → кнопки. Ход после подтверждения — этапами,
// диалог не закрывается до ответа (§5.4.1.2 п.6). Разметка — по образцу
// CreateDialog (.modal > .modal-card).

import { useEffect, useRef, useState } from 'react'
import { api, type DeletePreview, type DeleteResult } from '../../../api/client'

// обрыв связи (fetch reject) — канонический текст (СТ 5.4.1.2 п.12)
const NO_RESPONSE = 'Ответ не получен — проверьте состояние проекта в списке и повторите'

// последствия по группам — дословно СТ 5.4.1.2 п.3b
const CONSEQUENCES = {
  relations: 'связи будут удалены; задачи других проектов могут разблокироваться',
  storyChildrenOutside: 'будут отвязаны от историй',
  tasksInOutsideStories: 'будут удалены; истории других проектов пересчитаются',
  psiLinks: 'ссылки на задачи проекта будут очищены',
}

export function ProjectDeleteDialog({ project, onClose, onSuccess, onSync, onLoadError }: {
  project: { id: string; mnemonic: string; name: string }
  onClose: () => void
  /** 200 — диалог закрывает вкладка: тост с файлом копии и перезагрузка списка */
  onSuccess: (r: DeleteResult) => void
  /** список обновлён при открытом диалоге (503 — пауза, 500 и обрыв — проект на месте) */
  onSync: () => void
  /** предпросмотр не получен: диалог не открывается, текст — над списком (п.11) */
  onLoadError: (message: string) => void
}) {
  const [preview, setPreview] = useState<DeletePreview | null>(null)
  const [confirmText, setConfirmText] = useState('')
  const [ack, setAck] = useState(false)
  const [deleting, setDeleting] = useState(false)
  const [retryable, setRetryable] = useState(false) // 503 — активная кнопка «Повторить»
  const [error, setError] = useState<string | null>(null)

  // предпросмотр грузится один раз на открытие диалога; колбэк ошибки — через
  // ref (инлайн-стрелка родителя меняется каждый рендер — повторный fetch не нужен)
  const loadErrorRef = useRef(onLoadError)
  loadErrorRef.current = onLoadError
  useEffect(() => {
    let live = true
    api.deletePreview(project.id)
      .then((p) => { if (live) setPreview(p) })
      .catch((err: Error) => { if (live) loadErrorRef.current(err.message) })
    return () => { live = false }
  }, [project.id])

  const runDelete = async () => {
    if (!preview || deleting) return
    setDeleting(true)
    setError(null)
    setRetryable(false)
    try {
      // один DELETE (СТ 5.4.1.2 п.6); повтор после 503 идемпотентен —
      // отметка связей и мнемоника берутся из состояния диалога (не сбрасываются)
      const r = await api.deleteProject(project.id, {
        confirm: confirmText.trim(),
        ...(preview.hasCrossProject ? { acknowledgeCrossProject: ack } : {}),
      })
      onSuccess(r)
    } catch (err) {
      const e = err as Error & { status?: number }
      if (e.status === 503) {
        // «агенты не остановились»: диалог открыт, «Повторить», список — метка паузы
        setRetryable(true)
        setError(e.message)
        onSync()
      } else if (e.status === 400 || e.status === 409) {
        setError(e.message) // отказ проверки — данные не изменены
      } else if (typeof e.status === 'number') {
        setError(e.message) // 500 — откат, проект на месте
        onSync()
      } else {
        setError(NO_RESPONSE)
        onSync()
      }
    } finally {
      setDeleting(false)
    }
  }

  // мнемоника-гейт: trim, регистр не учитывается (AC-5.4.1.3; бэкенд — projects.py:403)
  const mnemonicOk = Boolean(preview)
    && confirmText.trim().toUpperCase() === preview!.project.mnemonic.toUpperCase()
  const canDelete = Boolean(preview) && mnemonicOk
    && (!preview!.hasCrossProject || ack) // без отметки связей кнопка недоступна (AC-5.4.1.4)
    && !deleting

  return (
    <div className="modal" onClick={deleting ? undefined : onClose}>
      <div className="modal-card del-card" onClick={(e) => e.stopPropagation()}>
        <div className="blk-h"><h3 style={{ fontSize: 15 }}>Удаление проекта</h3></div>
        {!preview && <div className="muted">Загрузка предпросмотра…</div>}
        {error && <div className="callout bad"><span className="ci">!</span><div className="body">{error}</div></div>}
        {preview && (
          <>
            <div className="del-proj">
              <b>{preview.project.name}</b> · <span className="mono">{preview.project.mnemonic}</span>
            </div>
            <div className="del-scale">
              <div className="muted">Масштаб удаления:</div>
              <ul>
                <li>Задачи: {preview.counts.tasks} (открытых: {preview.counts.openTasks})</li>
                <li>Прогоны: {preview.counts.runs} (идущих: {preview.counts.activeRuns})</li>
                <li>Записи хроники: {preview.counts.chronicle}</li>
                <li>Документы ПСИ: {preview.counts.psiDocuments}</li>
                <li>Связи задач: {preview.counts.relations}</li>
              </ul>
            </div>
            {preview.hasCrossProject && (
              <div className="del-cross">
                <b>Межпроектные связи</b>
                <ul>
                  {preview.crossProject.relations.length > 0 && (
                    <li>
                      Связи задач ({preview.crossProject.relations.length}) — {CONSEQUENCES.relations}
                      <div className="del-items">
                        {preview.crossProject.relations.map((r) => (
                          <div key={r.id}>
                            {r.task} → {r.otherTask} «{r.otherTaskTitle}» ({r.kind},{' '}
                            {r.direction === 'outgoing' ? 'исходящая' : 'входящая'}, проект {r.otherProject})
                          </div>
                        ))}
                      </div>
                    </li>
                  )}
                  {preview.crossProject.storyChildrenOutside.length > 0 && (
                    <li>
                      Задачи других проектов в историях этого проекта ({preview.crossProject.storyChildrenOutside.length}) — {CONSEQUENCES.storyChildrenOutside}
                      <div className="del-items">
                        {preview.crossProject.storyChildrenOutside.map((r) => (
                          <div key={r.task + r.story}>{r.task} «{r.taskTitle}» (проект {r.otherProject}) в истории {r.story}</div>
                        ))}
                      </div>
                    </li>
                  )}
                  {preview.crossProject.tasksInOutsideStories.length > 0 && (
                    <li>
                      Задачи этого проекта в историях других проектов ({preview.crossProject.tasksInOutsideStories.length}) — {CONSEQUENCES.tasksInOutsideStories}
                      <div className="del-items">
                        {preview.crossProject.tasksInOutsideStories.map((r) => (
                          <div key={r.task + r.story}>{r.task} в истории {r.story} (проект {r.storyProject})</div>
                        ))}
                      </div>
                    </li>
                  )}
                  {preview.crossProject.psiLinks.length > 0 && (
                    <li>
                      Пункты ПСИ историй других проектов ({preview.crossProject.psiLinks.length}) — {CONSEQUENCES.psiLinks}
                      <div className="del-items">
                        {preview.crossProject.psiLinks.map((r, i) => (
                          <div key={r.story + String(r.itemPosition) + r.task + String(i)}>
                            {r.story} п.{r.itemPosition} ({r.linkKind === 'bug_task' ? 'задача-баг' : 'покрытие'}) → {r.task} (проект {r.storyProject})
                          </div>
                        ))}
                      </div>
                    </li>
                  )}
                </ul>
                {/* обязательный отдельный переключатель (AC-5.4.1.4) */}
                <label className="del-ack">
                  <input type="checkbox" checked={ack} onChange={(e) => setAck(e.target.checked)} />
                  Понимаю последствия для задач других проектов
                </label>
              </div>
            )}
            <div className="callout bad">
              <span className="ci">!</span>
              <div className="body">
                Удаление необратимо — восстановление только вручную из файла копии.
                Папка проекта на диске и ветки task/&lt;код&gt; не удаляются.
              </div>
            </div>
            <div className="f-field">
              <label>Введите мнемонику проекта для подтверждения</label>
              <input value={confirmText} placeholder={preview.project.mnemonic}
                onChange={(e) => setConfirmText(e.target.value)} />
            </div>
            {/* ожидание сообщается заранее (СТ 5.4.1.2 п.6) */}
            <div className="muted del-wait">
              Удаление занимает до 75 секунд: мы остановим агентов проекта и сохраним копию данных.
            </div>
            {deleting && (
              <div className="del-stages">
                <div className="del-stage active">Останавливаем агентов проекта…</div>
                <div className="del-stage">Сохраняем копию и удаляем…</div>
              </div>
            )}
            <div className="edit-actions" style={{ justifyContent: 'flex-end' }}>
              {/* «Повторить» (503) связана тем же гейтом canDelete (ревью A-1):
                испорченная после отказа мнемоника/снятая отметка не уходят
                в заведомо невалидный DELETE */}
              <button className="btn danger" disabled={!canDelete} onClick={() => void runDelete()}>
                {retryable ? 'Повторить' : 'Удалить'}
              </button>
              <button className="btn" disabled={deleting} onClick={onClose}>Отмена</button>
            </div>
          </>
        )}
      </div>
    </div>
  )
}
