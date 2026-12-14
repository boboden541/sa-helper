#!/usr/bin/env bash
# AH-293 контрольный перепрогон (qa_report v4): подъём песка harness-ah293.
# Compose-плагин в этой среде неработоспособен («unknown flag: --env-file», qa_report v2
# «Границы»), поэтому стек повторяет docker-compose.yml ресурс за ресурсом через docker run
# (практика раунда 2, qa_progress.md «Инфраструктура»).
# Образы: harness-ah293-backend/daemon:latest, собранные из worktree ветки task/AH-293;
# продуктовый код 655f940..47f36cc идентичен (дельта тест-only — e2e-спека + CHANGELOG).
# Фронтенд-контейнер НЕ создаётся: сборку ветки отдаёт vite preview :4173
# (qa_prep_v2 §1: «контейнерный фронтенд песка не используется»).
set -euo pipefail

NET=harness-ah293_default
PG=harness-ah293-postgres
BE=harness-ah293-backend
DA=harness-ah293-daemon
LI=harness-ah293-litellm
HOST_HOME=/Users/rustam   # путь на стороне docker-демона (как у живого стека, docker inspect)
AIH=/Users/rustam/Desktop/my_projects/sa-helper-github/sa-helper/ai-harness

# Ключ шифрования токенов подключений (qa_report v5, раунд 4): пустой ключ =
# POST /connections отвечает 400 и e2e full-sweep:16 падает. Читаем из живого .env
# (значение не печатаем); если файла нет — пусто + предупреждение.
TOKEN_KEY=""
ENV_SRC=""
# Путь docker-демона доступен только на хосте; в среде агента живой чекаут виден
# через /app/host-home (worktree AH-293, раунд 6: WARN-страж сработал на пустом пути).
if [ -f "$AIH/.env" ]; then ENV_SRC="$AIH/.env"; fi
if [ -z "$ENV_SRC" ] && [ -f /app/host-home/Desktop/my_projects/sa-helper-github/sa-helper/ai-harness/.env ]; then
  ENV_SRC=/app/host-home/Desktop/my_projects/sa-helper-github/sa-helper/ai-harness/.env
fi
if [ -n "$ENV_SRC" ]; then
  TOKEN_KEY=$(grep '^AI_HARNESS_TOKEN_KEY=' "$ENV_SRC" | head -1 | cut -d= -f2- | sed -e 's/^"//' -e 's/"$//')
fi
[ -n "$TOKEN_KEY" ] || echo "WARN: AI_HARNESS_TOKEN_KEY пуст — сохранение подключений на песке даст 400"

docker network create "$NET" 2>/dev/null || echo "net $NET exists"

run_if_absent() { # $1 name, rest: args
  local name=$1; shift
  if docker ps -a --format '{{.Names}}' | grep -qx "$name"; then
    echo "container $name exists — skip"; return 0
  fi
  docker run -d --name "$name" "$@"
}

# --- postgres (том harness-ah293_pgdata — засеянная база раунда 2) ---
run_if_absent "$PG" \
  --restart unless-stopped --network "$NET" --network-alias postgres \
  -p 127.0.0.1:24333:5432 \
  -e POSTGRES_DB=ai_harness_ah293 -e POSTGRES_USER=harness -e POSTGRES_PASSWORD=harness \
  -v harness-ah293_pgdata:/var/lib/postgresql/data \
  --health-cmd "pg_isready -U harness -d ai_harness" \
  --health-interval 3s --health-timeout 3s --health-retries 20 \
  postgres:16-alpine >/dev/null

for i in $(seq 1 30); do
  st=$(docker inspect --format '{{.State.Health.Status}}' "$PG" 2>/dev/null || echo starting)
  [ "$st" = healthy ] && break; sleep 2
done
echo "postgres health: $st"

# --- backend (API песка :24000) ---
run_if_absent "$BE" \
  --restart unless-stopped --network "$NET" --network-alias backend \
  -p 127.0.0.1:24000:8000 \
  -e DATABASE_URL=postgresql+asyncpg://harness:harness@postgres:5432/ai_harness_ah293 \
  -e AI_HARNESS_TOKEN_KEY="$TOKEN_KEY" -e SESSION_TTL_HOURS=12 \
  -e HARNESS_HOST_HOME="$HOST_HOME" -e HARNESS_CONTAINER_HOME=/app/host-home \
  --dns 8.8.8.8 --add-host host.docker.internal:host-gateway \
  -v "$HOST_HOME":/app/host-home \
  -v "$AIH/.harness":/app/host-harness \
  -v "$AIH/.harness/claude-config":/root/.claude \
  -v /var/run/docker.sock:/var/run/docker.sock \
  --health-cmd "python -c \"import urllib.request;urllib.request.urlopen('http://localhost:8000/api/v1/healthz', timeout=3)\"" \
  --health-interval 15s --health-timeout 5s --health-retries 10 \
  harness-ah293-backend:latest >/dev/null

# --- litellm-сайдкар (том bridge общий с демоном) ---
run_if_absent "$LI" \
  --restart unless-stopped --network "$NET" --network-alias litellm \
  -e LITELLM_MASTER_KEY=sk-harness-bridge --dns 8.8.8.8 \
  -v harness-ah293_bridge:/app/bridge:ro \
  ghcr.io/berriai/litellm:main-stable --config /app/bridge/config.yaml --port 4000 >/dev/null

# --- демон песка (fake-runner, пульс для daemonAlive) ---
run_if_absent "$DA" \
  --restart unless-stopped --network "$NET" --network-alias daemon \
  -e DATABASE_URL=postgresql+asyncpg://harness:harness@postgres:5432/ai_harness_ah293 \
  -e DAEMON_TICK_SECONDS=30 -e DAEMON_FAKE_RUNNER=1 \
  -e AI_HARNESS_TOKEN_KEY="$TOKEN_KEY" \
  -e HARNESS_HOST_HOME="$HOST_HOME" -e HARNESS_CONTAINER_HOME=/app/host-home \
  -e LITELLM_URL=http://litellm:4000 -e LITELLM_MASTER_KEY=sk-harness-bridge \
  -e BRIDGE_CONFIG_PATH=/app/bridge-config/config.yaml -e BRIDGE_CONTAINER="$LI" \
  --dns 8.8.8.8 --add-host host.docker.internal:host-gateway \
  -v "$HOST_HOME":/app/host-home \
  -v harness-ah293_bridge:/app/bridge-config \
  -v /var/run/docker.sock:/var/run/docker.sock \
  harness-ah293-daemon:latest python -m daemon.main >/dev/null

echo "--- waiting backend healthz ---"
ok=""
for i in $(seq 1 60); do
  code=$(curl -s -o /dev/null -w '%{http_code}' -m 3 http://host.docker.internal:24000/api/v1/healthz || true)
  if [ "$code" = 200 ]; then ok=yes; break; fi; sleep 2
done
echo "backend healthz: ${ok:-FAILED}"

echo "--- sandbox DB state ---"
docker exec "$PG" psql -U harness -d ai_harness_ah293 -t -c \
  "SELECT 'actors='||count(*) FROM \"user\"" 2>/dev/null || true
docker exec "$PG" psql -U harness -d ai_harness_ah293 -t -c \
  "SELECT 'projects='||count(*) FROM project" 2>/dev/null || true
docker exec "$PG" psql -U harness -d ai_harness_ah293 -t -c \
  "SELECT 'daemon.paused='||coalesce(value,'<absent>') FROM app_setting WHERE key='daemon.paused'" 2>/dev/null || true
echo "--- pipeline-status ---"
curl -s -m 8 http://host.docker.internal:24000/api/v1/pipeline-status; echo
