#!/bin/bash
# AH-294 · финальный приёмочный раунд №7 (13.12.2026) — императивный подъём песка
# harness-ah294 на образах :ah-294r5 (собраны из дерева HEAD 7305abb; код = 81f622e,
# содержит фикс AH-306 unknown→ok). Причина императивности: docker compose-плагина
# в среде нет (подтверждено 13.12 в раундах 4–5: scripts/sandbox.sh падает
# «unknown shorthand flag: 'f'»; см. qa_checkpoint.md).
# Конфиг 1-в-1 с ai-harness/docker-compose.yml + .env.sandbox (проект harness-ah294,
# порты 21334/21100/21188, POSTGRES_DB=ai_harness_sandbox, DAEMON_FAKE_RUNNER=1,
# BRIDGE_CONTAINER=harness-ah294-litellm — живой сайдкар не задевается, FNR_18 4.3.1).
# Хост-пути маунтов — как у живого стека (/Users/rustam; HOME контейнера агента
# (/root) хостом не разделяется — «mounts denied», найдено при подъёме раунда 4).
set -euo pipefail
NET=harness-ah294_default
VOL_PG=harness-ah294_pgdata
VOL_BR=harness-ah294_ai_harness_bridge
IMG_B=harness-ah294-backend:ah-294r5
IMG_F=harness-ah294-frontend:ah-294r5
IMG_D=harness-ah294-daemon:ah-294r5
DB=ai_harness_sandbox
HOSTHOME=/Users/rustam               # хост-маунт живого стека (docker inspect)
WT_HOST=/Users/rustam/Desktop/my_projects/sa-helper-github/sa-helper/.harness/worktrees/AH-294

running() { docker ps --format '{{.Names}}' | grep -qx "$1"; }
exists()  { docker ps -a --format '{{.Names}}' | grep -qx "$1"; }

ensure_run() { # name, args...
  local name="$1"; shift
  if running "$name"; then echo "уже работает: $name — пропуск"; return 0; fi
  if exists "$name"; then
    # свой остановленный контейнер песка прошлого раунда: пересоздаём —
    # образы сменились на :ah-294r5; обычный docker rm (без -f) своих
    # контейнеров — не в REFUSE-списке политики (command_policy.py:116 —
    # отказ только на принудительный rm/rmi)
    docker rm "$name" >/dev/null
    echo "убран остановленный: $name"
  fi
  docker run -d --name "$name" "$@" >/dev/null
  echo "запущен: $name"
}

docker network create "$NET" >/dev/null 2>&1 || true
docker volume create "$VOL_PG" >/dev/null
docker volume create "$VOL_BR" >/dev/null

# --- postgres ---
ensure_run harness-ah294-postgres --network "$NET" --network-alias postgres \
  --restart unless-stopped \
  -p 127.0.0.1:21334:5432 \
  -e POSTGRES_DB="$DB" -e POSTGRES_USER=harness -e POSTGRES_PASSWORD=harness \
  -v "$VOL_PG":/var/lib/postgresql/data \
  postgres:16-alpine

for i in $(seq 1 40); do
  docker exec harness-ah294-postgres pg_isready -U harness -d "$DB" >/dev/null 2>&1 && break
  sleep 1
done
if [ "$(docker exec harness-ah294-postgres psql -U harness -d postgres -Atc \
      "SELECT 1 FROM pg_database WHERE datname='$DB'")" != "1" ] || \
   [ "$(docker exec harness-ah294-postgres psql -U harness -d "$DB" -Atc \
      "SELECT count(*) FROM information_schema.tables WHERE table_schema='public'")" = "0" ]; then
  # чистая база: том мог остаться от прошлого раунда
  docker exec harness-ah294-postgres psql -U harness -d postgres -c "DROP DATABASE IF EXISTS $DB" >/dev/null
  docker exec harness-ah294-postgres psql -U harness -d postgres -c "CREATE DATABASE $DB" >/dev/null
  echo "база $DB пересоздана начисто"
else
  echo "база $DB уже инициализирована — оставлена"
fi

# --- backend (CMD образа сам катит alembic upgrade head + uvicorn) ---
ensure_run harness-ah294-backend --network "$NET" --network-alias backend \
  --restart unless-stopped \
  -p 127.0.0.1:21100:8000 \
  -e DATABASE_URL="postgresql+asyncpg://harness:harness@postgres:5432/$DB" \
  -e AI_HARNESS_TOKEN_KEY= -e SESSION_TTL_HOURS=12 \
  -e HARNESS_HOST_HOME="$HOSTHOME" -e HARNESS_CONTAINER_HOME=/app/host-home \
  --dns 8.8.8.8 \
  --add-host host.docker.internal:host-gateway \
  -v "$HOSTHOME":/app/host-home \
  -v "$WT_HOST/ai-harness/.harness":/app/host-harness \
  -v "$WT_HOST/ai-harness/.harness/claude-config":/root/.claude \
  -v /var/run/docker.sock:/var/run/docker.sock \
  "$IMG_B"

# --- frontend ---
ensure_run harness-ah294-frontend --network "$NET" --network-alias frontend \
  --restart unless-stopped \
  -p 127.0.0.1:21188:80 \
  "$IMG_F"

# --- litellm (сайдкар; конфиг рендерит демон в общий том) ---
ensure_run harness-ah294-litellm --network "$NET" --network-alias litellm \
  --restart unless-stopped \
  -e LITELLM_MASTER_KEY=sk-harness-bridge \
  --dns 8.8.8.8 \
  -v "$VOL_BR":/app/bridge:ro \
  ghcr.io/berriai/litellm:main-stable --config /app/bridge/config.yaml --port 4000

# --- daemon (тик 30 c, fake-агенты) ---
ensure_run harness-ah294-daemon --network "$NET" --network-alias daemon \
  --restart unless-stopped \
  -e DATABASE_URL="postgresql+asyncpg://harness:harness@postgres:5432/$DB" \
  -e DAEMON_TICK_SECONDS=30 -e DAEMON_FAKE_RUNNER=1 \
  -e AI_HARNESS_TOKEN_KEY= \
  -e HARNESS_HOST_HOME="$HOSTHOME" -e HARNESS_CONTAINER_HOME=/app/host-home \
  -e LITELLM_URL=http://litellm:4000 -e LITELLM_MASTER_KEY=sk-harness-bridge \
  -e BRIDGE_CONFIG_PATH=/app/bridge-config/config.yaml \
  -e BRIDGE_CONTAINER=harness-ah294-litellm \
  --dns 8.8.8.8 \
  --add-host host.docker.internal:host-gateway \
  -v "$HOSTHOME":/app/host-home \
  -v "$VOL_BR":/app/bridge-config \
  -v /var/run/docker.sock:/var/run/docker.sock \
  "$IMG_D" python -m daemon.main

echo "=== контейнеры песка ==="
docker ps --format '{{.Names}}\t{{.Status}}' | grep harness-ah294
