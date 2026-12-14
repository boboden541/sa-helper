// Модель кнопки конвейера (AH-293, СТ FNR_17 §5.1.1 + §8.1) — чистые функции
// без React: машина состояний, подписи, тексты подтверждений, строка демона.
// Макет утверждён владельцем 12.12.2026 (ask_person, пункт 1 чеклиста, риск
// R-08) — состав §5.1.1.2.1, цвета митигации R-08. Проверяется юнит-тестами.

import type { PipelineStatus } from '../../api/client'

// Служебные фазы данных (СТ §5.1.1.2.1, правила 4 и 10): до первого ответа и
// при ошибке запроса достоверного состояния нет.
export type PipelinePhase = 'loading' | 'ready' | 'offline'

// Достоверные состояния кнопки (data-state для e2e), приоритет — СТ §8.1
export type PipelineStateKey =
  | 'loading' | 'running' | 'stopping' | 'paused' | 'daemon-down' | 'offline'

export function pipelineStateKey(phase: PipelinePhase, s: PipelineStatus | null): PipelineStateKey {
  if (phase === 'loading') return 'loading'
  if (phase === 'offline' || !s) return 'offline'
  // правило 6 (AC-5.1.1.6): пауза > демон не отвечает > останавливаем > работает
  if (s.paused) return 'paused'
  if (!s.daemonAlive) return 'daemon-down'
  if (s.stoppingRuns > 0) return 'stopping'
  return 'running'
}

export const STATE_LABEL: Record<PipelineStateKey, string> = {
  loading: '—',
  running: 'работает',
  stopping: 'останавливаем',
  paused: 'пауза',
  'daemon-down': 'демон не отвечает',
  offline: 'нет связи',
}

// Правило 11 (доступность, AC-5.1.1.12): состояние — не только цветом
export const STATE_ARIA: Record<PipelineStateKey, string> = {
  loading: 'Состояние конвейера загружается',
  running: 'Конвейер работает',
  stopping: 'Конвейер останавливает прогоны',
  paused: 'Конвейер на паузе',
  'daemon-down': 'Демон не отвечает',
  offline: 'Нет связи с сервером',
}

// Действие нажатия — вторая половина текстовой подсказки для вспомогательных
// технологий; же текст идёт в title кнопки
export function stateHint(key: PipelineStateKey): string {
  switch (key) {
    case 'loading':
      return 'Кнопка неактивна, пока состояние конвейера не загружено'
    case 'offline':
      return 'Кнопка неактивна, состояние обновится автоматически'
    case 'paused':
      return 'Нажмите, чтобы снять паузу всего конвейера; паузы проектов останутся'
    case 'daemon-down':
      return 'Нажмите, чтобы поставить весь конвейер на паузу — демон не отвечает и выполнит остановку агентов, когда заработает'
    default:
      return 'Нажмите, чтобы поставить весь конвейер на паузу'
  }
}

// Число активных прогонов показывается в «работает», «останавливаем» и «пауза»
// (состав §5.1.1.2.1); «без числа» в СТ прописано только для «демон не отвечает»
export function showsRuns(key: PipelineStateKey): boolean {
  return key === 'running' || key === 'stopping' || key === 'paused'
}

// Метка пауз проектов (AC-5.1.1.5): «пауза в 1 проекте» / «пауза в N проектах»;
// на узком экране сокращается до «пауза: N» (переключает CSS, обе в DOM)
export function pausedProjectsLabel(n: number): string {
  return n === 1 ? 'пауза в 1 проекте' : `пауза в ${n} проектах`
}

export function pausedProjectsShort(n: number): string {
  return `пауза: ${n}`
}

// M в подтверждении — минуты с округлением вверх (dossier §6.5);
// при stopGraceSeconds = 0 шаблон СТ даёт «до 0 минут» — ветвления нет (U-d468b362-сосед)
export function graceMinutes(seconds: number): number {
  return Math.ceil(seconds / 60)
}

// Тексты подтверждений — дословно СТ §5.1.1.2.8 (AC-5.1.1.11); N = activeRuns.
// Для «демон не отвечает» добавляется предупреждение из СТ §5.1.1.2.3
export function pauseConfirmText(
  activeRuns: number, stopGraceSeconds: number, opts?: { daemonDown?: boolean },
): string {
  const base =
    'Поставить весь конвейер на паузу? Новые агенты не запустятся, автоматика остановлена, ' +
    `работающие агенты (${activeRuns}) завершат работу с документом передачи — ` +
    `до ${graceMinutes(stopGraceSeconds)} минут. Паузы проектов не меняются. Чат Eve продолжит работать.`
  return opts?.daemonDown
    ? `${base} Демон сейчас не отвечает — остановку работающих агентов он выполнит, когда заработает.`
    : base
}

export function resumeConfirmText(): string {
  return 'Возобновить весь конвейер? Демон вернёт запуск агентов и автоматику. Паузы проектов останутся.'
}

// Строка демона в боковой панели (СТ §5.1.1.2.12, AC-5.1.1.10). «Не отвечает»
// старше «ПАУЗА» — порядок правил в СТ; в «загрузке» и «нет связи» — как сегодня
export type DaemonLineKey = 'down' | 'paused' | 'normal'

export function daemonLineKey(phase: PipelinePhase, s: PipelineStatus | null): DaemonLineKey {
  if (phase !== 'ready' || !s) return 'normal'
  if (!s.daemonAlive) return 'down'
  if (s.paused) return 'paused'
  return 'normal'
}
