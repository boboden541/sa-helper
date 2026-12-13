#!/bin/bash
# AH-294 · раунд №18 — подъём/снос песка на образах :ah-294r3 (qa_prep v3, 13.12.2026).
#
# Образы собраны из дерева HEAD 97bc4bd (код = merge 2aa74b8, проверено sha256/marker-пробами
# в scripts/round5-image-probe.md): ai-harness-{backend,frontend,daemon}:ah-294r3.
# Портa: backend 21100, frontend 21188, postgres 21334, adminer 21181 (диапазон 21xxx легален).
# ВАЖНО: не задавать HARNESS_SANDBOX_PROJECT в шелле — он перебивает COMPOSE_PROJECT_NAME.
#
# Использование (из корня чекаута):
#   bash .harness/plans/AH-294/scripts/up-ah294r3.sh up    # записать ai-harness/.env.sandbox и поднять песок
#   bash .harness/plans/AH-294/scripts/up-ah294r3.sh down  # снести песок с томами (по завершении раунда)
#   bash .harness/plans/AH-294/scripts/up-ah294r3.sh ps    # состояние стека
#
# Перед up проверить занятость портов чужими песками:
#   docker ps --format '{{.Names}} {{.Ports}}' | grep -E '2110[0]|2118[8]|2133[4]'

set -euo pipefail
CMD="${1:-ps}"
ROOT="$(cd "$(dirname "$0")/../../../.." && pwd)"
ENV_FILE="$ROOT/ai-harness/.env.sandbox"

write_env() {
    cat > "$ENV_FILE" <<EOF
# AH-294 раунд №18 (сгенерировано up-ah294r3.sh, 13.12.2026) — песок на :ah-294r3
COMPOSE_PROJECT_NAME=harness-ah294

AH_POSTGRES_PORT=21334
AH_BACKEND_PORT=21100
AH_FRONTEND_PORT=21188
AH_ADMINER_PORT=21181

AH_PG_CNAME=harness-ah294-postgres
AH_BACKEND_CNAME=harness-ah294-backend
AH_FRONTEND_CNAME=harness-ah294-frontend
AH_DAEMON_CNAME=harness-ah294-daemon
AH_LITELLM_CNAME=harness-ah294-litellm
AH_BRIDGE_CNAME=harness-ah294-litellm
AH_ADMINER_CNAME=harness-ah294-adminer

POSTGRES_DB=ai_harness_sandbox
AH_PGDATA_VOLUME=harness-ah294_pgdata

AH_BACKEND_IMAGE=ai-harness-backend:ah-294r3
AH_FRONTEND_IMAGE=ai-harness-frontend:ah-294r3
AH_DAEMON_IMAGE=ai-harness-daemon:ah-294r3

# Профиль демона песка: fake-агенты (СТ 4.3.2) — конвейер без провайдера
DAEMON_FAKE_RUNNER=1
EOF
    echo "Записан $ENV_FILE"
}

case "$CMD" in
    up)   write_env; bash "$ROOT/scripts/sandbox.sh" up ;;
    down) bash "$ROOT/scripts/sandbox.sh" down ;;
    ps)   bash "$ROOT/scripts/sandbox.sh" ps ;;
    *)    echo "использование: up-ah294r3.sh up|down|ps" >&2; exit 1 ;;
esac
