#!/bin/bash
# Песочный контур AI-Harness (СТ FNR_18 §4.3.1): поднять/снести вторую копию
# трекера на портах 21xxx со своей базой. Штатный канал compose, проект песка
# — harness-sandbox (или HARNESS_SANDBOX_PROJECT). Пробы регистрируют созданное
# в реестр ресурсов (mcp__harness__resource_register) — уборку делает демон.
#
#   scripts/sandbox.sh build # собрать образы песка (compose build по секциям build:)
#   scripts/sandbox.sh up    # поднять песок (env из ai-harness/.env.sandbox)
#   scripts/sandbox.sh down  # снести песок с томами (уборка вручную)
#   scripts/sandbox.sh ps    # состояние
#
# env-файл подгружается в окружение shell (set -a / . file / set +a), а не через
# --env-file: плагин compose 5.8.1 флаг --env-file не поддерживает (найдено
# 12.12.2026, AH-295). Интерполяция ${VAR} в docker-compose.yml резолвится из
# окружения так же, как из --env-file.

set -euo pipefail
CMD="${1:-ps}"
DIR="$(cd "$(dirname "$0")/../ai-harness" && pwd)"
ENV_FILE="$DIR/.env.sandbox"

if [ ! -f "$ENV_FILE" ]; then
    echo "Нет $ENV_FILE — скопируйте .env.sandbox.example и поправьте при нужде" >&2
    exit 1
fi

load_env() {
    set -a
    # shellcheck disable=SC1090
    . "$ENV_FILE"
    set +a
}

# проект compose — ПОСЛЕ load_env: COMPOSE_PROJECT_NAME из env песка главнее
# дефолта (иначе -p с дефолтом уводит контейнеры чужого проекта песка —
# найдено 12.12.2026, AH-295: сеть/лейблы пересекались с активным стеком).
# Приоритет: HARNESS_SANDBOX_PROJECT (внешнее окружение) > COMPOSE_PROJECT_NAME
# (env песка) > harness-sandbox.
load_env
PROJECT="${HARNESS_SANDBOX_PROJECT:-${COMPOSE_PROJECT_NAME:-harness-sandbox}}"

# необязательный override (AH_SANDBOX_OVERRIDE в env песка): локальные
# правки биндов (например хостовые пути вместо относительных)
compose_files() {
    F="-f $DIR/docker-compose.yml"
    if [ -n "${AH_SANDBOX_OVERRIDE:-}" ] && [ -f "$AH_SANDBOX_OVERRIDE" ]; then
        F="$F -f $AH_SANDBOX_OVERRIDE"
    fi
    echo "$F"
}

case "$CMD" in
    build)
        cd "$DIR"
        docker compose $(compose_files) -p "$PROJECT" build backend frontend daemon
        ;;
    up)
        cd "$DIR"
        docker compose $(compose_files) -p "$PROJECT" --profile daemon up -d
        echo "Песок ${PROJECT} поднят (порты и имена — из ${ENV_FILE})"
        ;;
    down)
        cd "$DIR"
        docker compose $(compose_files) -p "$PROJECT" --profile daemon down -v --remove-orphans
        echo "Песок ${PROJECT} снесён с томами"
        ;;
    ps)
        cd "$DIR"
        docker compose $(compose_files) -p "$PROJECT" ps
        ;;
    *)
        echo "использование: sandbox.sh up|down|ps" >&2
        exit 1
        ;;
esac
