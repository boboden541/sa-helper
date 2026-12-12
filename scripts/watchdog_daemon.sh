#!/bin/bash
# Watchdog пульса демона AI-Harness (СТ FNR_18 §4.1.2, этап 0).
#
# Задача: при затухании пульса живого демона (app_setting daemon:heartbeat)
# восстановить контейнер демона ШТАТНЫМ каналом стека (docker compose up -d
# daemon в каталоге ai-harness) — без ручных подмен контейнеров.
#
# Механика:
#   - возраст пульса считает сам postgres (UTC-корректно; локальная TZ и сон
#     macOS не искажают);
#   - «машина спала»: при первом устаревании — повторная проверка через паузу
#     (после пробуждения демон тикает и пульс оживает сам; ложных рестартов нет);
#   - контейнер running + пульс устарел = зависший процесс — рестарт;
#   - N неудачных восстановлений подряд → попытки прекращаются, уведомление
#     владельцу (macOS notification + журнал).
#
# Параметры (env): WATCHDOG_THRESHOLD (сек, 300), WATCHDOG_CYCLE (сек, 120),
# WATCHDOG_MAX_FAILS (3), WATCHDOG_LOG (~/Library/Logs/ai-harness-watchdog.log).
# Режим: --once — одна проверка (для тестов и CI), без цикла.
#
# Установка (хост): scripts/install_watchdog.sh

set -u

THRESHOLD="${WATCHDOG_THRESHOLD:-300}"
CYCLE="${WATCHDOG_CYCLE:-120}"
MAX_FAILS="${WATCHDOG_MAX_FAILS:-3}"
LOG="${WATCHDOG_LOG:-$HOME/Library/Logs/ai-harness-watchdog.log}"
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
COMPOSE_DIR="$(cd "$SCRIPT_DIR/../ai-harness" 2>/dev/null && pwd)"
ONCE=0
[ "${1:-}" = "--once" ] && ONCE=1

mkdir -p "$(dirname "$LOG")" 2>/dev/null || true

log() { echo "$(date '+%Y-%m-%d %H:%M:%S') $*" >> "$LOG"; }

notify() {
    # уведомление владельцу; не критичен — сбой глотается
    command -v osascript >/dev/null 2>&1 && \
        osascript -e "display notification \"$1\" with title \"AI-Harness watchdog\"" >/dev/null 2>&1
    log "УВЕДОМЛЕНИЕ: $1"
}

hb_age_seconds() {
    # возраст пульса в секундах; пусто/ошибка → -1 (postgres недоступен)
    docker exec ai-harness-postgres psql -U harness -d ai_harness -tAc \
        "SELECT coalesce(extract(epoch FROM now() - to_timestamp(value,'YYYY-MM-DD\"T\"HH24:MI:SS')), -1)::int
         FROM app_setting WHERE key='daemon:heartbeat'" 2>/dev/null | tr -d '[:space:]'
}

container_state() {
    docker inspect -f '{{.State.Status}}' ai-harness-daemon 2>/dev/null || echo "missing"
}

restart_daemon() {
    (cd "$COMPOSE_DIR" && docker compose up -d daemon >/dev/null 2>&1)
    #compose-канал с профилем — фолбэк для сборок, где сервис под профилем
    if [ "$(container_state)" != "running" ]; then
        (cd "$COMPOSE_DIR" && docker compose --profile daemon up -d daemon >/dev/null 2>&1)
    fi
    [ "$(container_state)" = "running" ]
}

fail_streak=0
while true; do
    age="$(hb_age_seconds)"
    if [ "$age" = "-1" ] || [ -z "$age" ]; then
        # postgres недоступен — рестарт демона бессмыслен, следим дальше
        log "postgres недоступен — пропускаю цикл"
    else
        if [ "$age" -gt "$THRESHOLD" ]; then
            # «машина спала»/пробуждение: одна повторная проверка после паузы
            sleep 70
            age="$(hb_age_seconds)"
        fi
        if [ -n "$age" ] && [ "$age" != "-1" ] && [ "$age" -gt "$THRESHOLD" ]; then
            state="$(container_state)"
            log "пульс устарел на ${age}с (порог ${THRESHOLD}с), контейнер: $state — восстановление"
            if restart_daemon; then
                log "демон поднят штатным каналом compose"
                fail_streak=0
            else
                fail_streak=$((fail_streak + 1))
                log "рестарт не удался (серия $fail_streak/$MAX_FAILS)"
                if [ "$fail_streak" -ge "$MAX_FAILS" ]; then
                    notify "Демон не восстанавливается $MAX_FAILS раз подряд — нужно вмешательство"
                    fail_streak=0
                fi
            fi
        fi
    fi
    [ "$ONCE" = "1" ] && exit 0
    sleep "$CYCLE"
done
