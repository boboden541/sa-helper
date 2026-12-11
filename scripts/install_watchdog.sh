#!/bin/bash
# Установка watchdog пульса демона в LaunchAgent (macOS, СТ FNR_18 §4.1.2).
# Идемпотентно: повторный запуск пересоздаёт агент с текущим скриптом.
# Удаление: launchctl bootout gui/$(id -u) ~/Library/LaunchAgents/com.ai-harness.daemon-watchdog.plist

set -euo pipefail

LABEL="com.ai-harness.daemon-watchdog"
SCRIPT_SRC="$(cd "$(dirname "$0")" && pwd)/watchdog_daemon.sh"
PLIST_SRC="$(cd "$(dirname "$0")" && pwd)/$LABEL.plist"
PLIST_DST="$HOME/Library/LaunchAgents/$LABEL.plist"
# launchd не исполняет скрипты из защищённых TCC-каталогов (Desktop и пр.) —
# рабочая копия живёт в Library, репозиторий остаётся источником правды
APP_DIR="$HOME/Library/Application Support/ai-harness"

launchctl bootout "gui/$(id -u)" "$PLIST_DST" 2>/dev/null || true
mkdir -p "$HOME/Library/LaunchAgents" "$HOME/Library/Logs" "$APP_DIR"
cp "$SCRIPT_SRC" "$APP_DIR/watchdog_daemon.sh"
chmod +x "$APP_DIR/watchdog_daemon.sh"
sed -e "s|__SCRIPT__|$APP_DIR/watchdog_daemon.sh|g" \
    -e "s|__HOME__|$HOME|g" "$PLIST_SRC" > "$PLIST_DST"
chmod 644 "$PLIST_DST"
launchctl bootstrap "gui/$(id -u)" "$PLIST_DST"
launchctl kickstart -k "gui/$(id -u)/$LABEL"
echo "Установлено: $PLIST_DST (журнал: ~/Library/Logs/ai-harness-watchdog.log)"
