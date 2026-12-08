// Источник данных свёрнутой колонки «Отменено» и side-page отменённых
// (AH-191, T5 истории AH-185). Запрос один — api.tasks({ project,
// status: 'canceled', limit: '200' }); FastAPI молча игнорирует неизвестные
// query-параметры, поэтому «параметр не поддержан» видно только по ответу:
// чужие статусы в выдаче — бэкенд ещё не умеет status (T4/AH-190 не слита),
// и тот же сырой список фильтруется на клиенте. Второй запрос не нужен.
// После слияния T4 ответ приходит уже отфильтрованным — ветка фолбэка гаснет.

import type { TaskCard } from '../../api/client'

export function canceledOnly(items: TaskCard[]): TaskCard[] {
  const raw = items.some((t) => t.statusKey !== 'canceled')
  return raw ? items.filter((t) => t.statusKey === 'canceled') : items
}
