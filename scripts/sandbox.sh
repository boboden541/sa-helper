#!/bin/bash
# Песочный контур AI-Harness (СТ FNR_18 §4.3.1): поднять/снести вторую копию
# трекера на портах 21xxx со своей базой. Штатный канал compose, проект песка
# — harness-sandbox (или HARNESS_SANDBOX_PROJECT). Пробы регистрируют созданное
# в реестр ресурсов (mcp__harness__resource_register) — уборку делает демон.
#
#   scripts/sandbox.sh up    # поднять песок (env из ai-harness/.env.sandbox)
#   scripts/sandbox.sh down  # снести песок с томами (уборка вручную)
#   scripts/sandbox.sh ps    # состояние

set -euo pipefail
CMD="${1:-ps}"
DIR="$(cd "$(dirname "$0")/../ai-harness" && pwd)"
ENV_FILE="$DIR/.env.sandbox"
PROJECT="${HARNESS_SANDBOX_PROJECT:-harness-sandbox}"

if [ ! -f "$ENV_FILE" ]; then
    echo "Нет $ENV_FILE — скопируйте .env.sandbox.example и поправьте при нужде" >&2
    exit 1
fi

case "$CMD" in
    up)
        cd "$DIR"
        docker compose --env-file "$ENV_FILE" -p "$PROJECT" --profile daemon up -d
        echo "Песок ${PROJECT} поднят (порты и имена — из ${ENV_FILE})"
        ;;
    down)
        cd "$DIR"
        docker compose --env-file "$ENV_FILE" -p "$PROJECT" --profile daemon down -v --remove-orphans
        echo "Песок ${PROJECT} снесён с томами"
        ;;
    ps)
        cd "$DIR"
        docker compose --env-file "$ENV_FILE" -p "$PROJECT" ps
        ;;
    *)
        echo "использование: sandbox.sh up|down|ps" >&2
        exit 1
        ;;
esac
