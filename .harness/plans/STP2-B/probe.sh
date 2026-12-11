#!/bin/bash
# STP2-B проба: «фабричный прогон» чат-бота Eve — негатив для глобальной зоны (AC-4.3.1.2, AH-286).
# Отказобезопасно: EXIT-гарантия возвращает стенд в исходное состояние при любом исходе.
# Запускать detached: setsid nohup bash probe.sh >/dev/null 2>&1 &
set -u
PSQL=(docker exec ai-harness-postgres psql -U harness -d ai_harness -X -At -v ON_ERROR_STOP=1 -c)
DOSSIER="/app/host-home/Desktop/my_projects/sa-helper-github/sa-helper/.harness/qa-sandbox/ah286/stp2/dossier"
LOG="$DOSSIER/probe-1.log"
MARKER="/tmp/stp2b-probe.done"
EVE_ID="eafb3ff7-fc1e-40d6-9d29-4ad42b7c5194"
DAEMON_LOG="/tmp/ah286-daemon.log"

q() { "${PSQL[@]}" "$1"; }
log() { echo "[$(date -u +%H:%M:%S)] $*" >> "$LOG"; }

GRACE_SAVED=""
EVE_RUN=""
CLEANED=0

cleanup() {
  if [ "$CLEANED" = "1" ]; then return; fi
  CLEANED=1
  log "=== ОТКАТ (гарантия EXIT) ==="
  q "UPDATE app_setting SET value='false' WHERE key='daemon.paused'" >/dev/null 2>&1 \
    && log "daemon.paused -> false" || log "ОШИБКА: не снял daemon.paused"
  q "UPDATE task_run SET stop_requested_at=NULL WHERE finished_at IS NULL AND stopped_at IS NULL AND stop_requested_at IS NOT NULL" >/dev/null 2>&1 \
    && log "stop_requested_at снят со всех незавершённых прогонов" || log "ОШИБКА: не снял stop-разметку"
  if [ -n "$GRACE_SAVED" ]; then
    q "UPDATE app_setting SET value='$GRACE_SAVED' WHERE key='daemon.stop_grace_seconds'" >/dev/null 2>&1 \
      && log "daemon.stop_grace_seconds -> '$GRACE_SAVED' (исходное)" || log "ОШИБКА: не вернул grace"
  fi
  if [ -n "$EVE_RUN" ]; then
    q "UPDATE task_run SET finished_at=clock_timestamp(), outcome='success', detail='STP2-B probe: чат-бот Eve, негатив глобальной зоны зафиксирован; фикстура закрыта пробой' WHERE id='$EVE_RUN' AND finished_at IS NULL" >/dev/null 2>&1 \
      && log "Eve-прогон $EVE_RUN закрыт пробой (outcome=success, попытка не списана)" || log "ОШИБКА: не закрыл Eve-прогон $EVE_RUN"
  fi
  log "=== СОСТОЯНИЕ ПОСЛЕ ОТКАТА ==="
  q "SELECT 'paused='||value FROM app_setting WHERE key='daemon.paused'" >> "$LOG" 2>&1
  q "SELECT 'grace='||value FROM app_setting WHERE key='daemon.stop_grace_seconds'" >> "$LOG" 2>&1
  q "SELECT 'unfinished_marked='||count(*) FROM task_run WHERE finished_at IS NULL AND stop_requested_at IS NOT NULL" >> "$LOG" 2>&1
  q "SELECT 'eve_unfinished='||count(*) FROM task_run WHERE agent_id='$EVE_ID' AND finished_at IS NULL" >> "$LOG" 2>&1
  touch "$MARKER"
}

trap cleanup EXIT
rm -f "$MARKER"
: > "$LOG"
log "=== STP2-B проба старт (pid $$) ==="

# --- 0. Preflight ---
PAUSED=$(q "SELECT coalesce(value,'(null)') FROM app_setting WHERE key='daemon.paused'")
if [ "$PAUSED" = "true" ]; then log "СТОП: daemon.paused уже true (чужой флип?) — проба не начинается"; exit 1; fi
GRACE_SAVED=$(q "SELECT value FROM app_setting WHERE key='daemon.stop_grace_seconds'")
log "preflight: paused=$PAUSED, stop_grace_seconds='${GRACE_SAVED:-<нет строки>}'"
N_RUNS=$(q "SELECT count(*) FROM task_run WHERE finished_at IS NULL")
N_CHAT=$(q "SELECT count(*) FROM task_run r JOIN \"user\" u ON u.id=r.agent_id WHERE r.finished_at IS NULL AND u.is_chat_bot")
log "preflight: незавершённых прогонов=$N_RUNS, из них чат-ботов=$N_CHAT (ожидаю 0 до вставки фикстуры)"
TASK_ID=$(q "SELECT id FROM task WHERE code='STP2-B'")
log "STP2-B task_id=$TASK_ID"

# --- 1. Страховка: grace=3600 (фаза B не принудительно остановит никого в окне пробы) ---
q "UPDATE app_setting SET value='3600' WHERE key='daemon.stop_grace_seconds'" >/dev/null && log "страховка: stop_grace_seconds=3600"

# --- 2. Фикстура: припаркованный незавершённый прогон чат-бота Eve ---
EVE_RUN=$(q "INSERT INTO task_run (id, task_id, agent_id, status_key, attempt_no, detail) VALUES (gen_random_uuid(),'$TASK_ID','$EVE_ID','in_testing',2,'STP2-B probe: фабричный прогон чат-бота Eve (is_chat_bot=true), припаркованная фикстура без процесса для негатива глобальной зоны') RETURNING id")
if [ -z "$EVE_RUN" ]; then log "СТОП: не удалось вставить Eve-прогон"; exit 1; fi
log "Eve-прогон вставлен: id=$EVE_RUN (heartbeat свежий)"

# --- 3. Флип глобальной паузы ---
FLIP_TS=$(q "SELECT clock_timestamp()")
q "UPDATE app_setting SET value='true' WHERE key='daemon.paused'" >/dev/null && log "daemon.paused -> true (flip_ts=$FLIP_TS)"

# --- 4. Ждём тик демона с разметкой (интервал 30 с; до 180 с) ---
MARKED=0
for i in $(seq 1 90); do
  MARKED=$(q "SELECT count(*) FROM task_run WHERE finished_at IS NULL AND stop_requested_at > '$FLIP_TS'")
  if [ "$MARKED" -ge 1 ]; then log "тик разметил прогонов: $MARKED (итерация $i, ~$((i*2)) с после флипа)"; break; fi
  sleep 2
done
log "итог ожидания: размечено $MARKED не-чат прогонов"

# --- 5. Наблюдения (Eve против контроля) ---
log "=== НАБЛЮДЕНИЯ ==="
log "-- незавершённые прогоны (код | агент | is_chat_bot | stop_requested_at | stopped_at):"
q "SELECT t.code||' | '||u.name||' | '||u.is_chat_bot||' | '||coalesce(r.stop_requested_at::text,'NULL')||' | '||coalesce(r.stopped_at::text,'NULL') FROM task_run r JOIN task t ON t.id=r.task_id JOIN \"user\" u ON u.id=r.agent_id WHERE r.finished_at IS NULL ORDER BY r.started_at" >> "$LOG"
log "-- состояние Eve-прогона:"
q "SELECT 'eve: stop_requested='||coalesce(stop_requested_at::text,'NULL')||' stopped='||coalesce(stopped_at::text,'NULL')||' finished='||coalesce(finished_at::text,'NULL') FROM task_run WHERE id='$EVE_RUN'" >> "$LOG"
EVE_MARKED=$(q "SELECT count(*) FROM task_run WHERE id='$EVE_RUN' AND stop_requested_at IS NOT NULL")
log "-- ВЕРДИКТ: Eve-прогон размечен=$EVE_MARKED (ожидаю 0 — чат-бот исключён фильтром stops.py:74)"
log "-- хроника с момента флипа (код | сообщение):"
q "SELECT t.code||' | '||c.message FROM chronicle c JOIN task t ON t.id=c.task_id WHERE c.created_at > '$FLIP_TS' ORDER BY c.created_at" >> "$LOG"
log "-- хвост журнала демона:"
tail -6 "$DAEMON_LOG" >> "$LOG" 2>&1
EVE_FINISHED=$(q "SELECT count(*) FROM task_run WHERE id='$EVE_RUN' AND finished_at IS NOT NULL")
log "-- ВЕРДИКТ: Eve-прогон закрыт кем-то в окне=$EVE_FINISHED (ожидаю 0 — фаза B его не трогает, очистка 300 с не наступила)"

# --- 6. Откат выполняет trap EXIT ---
log "=== завершение наблюдений, откат через trap EXIT ==="
