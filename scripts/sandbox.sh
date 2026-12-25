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
# Клон-нода историй о конвейере (СТ FNR-20 4.1): песок, чья база восстановлена
# из свежего дампа живой БД; клон-демон стартует НА ПАУЗЕ (распауза — осознанный
# шаг теста с предусловием «прогоны клона остановлены»). Клон поднимает живой
# дамп, поэтому в клон-БД принудительно выключаются уборка и дозор — иначе
# клон-демон с копией реестра снёс бы РЕАЛЬНЫЕ пески живого контура.
#
#   scripts/sandbox.sh clone up <КОД>       # поднять клон: стек + свежий дамп + пауза
#   scripts/sandbox.sh clone refresh <КОД>  # свежий дамп поверх живого клона (снова пауза)
#   scripts/sandbox.sh clone down <КОД>     # снести клон с томами (при живом клон-демоне — с --yes)
#   scripts/sandbox.sh clone ps <КОД>       # состав клона: порты, возраст дампа, пауза
#
# Стенд задачи (25.12.2026): postgres-копия живой БД + backend на своих портах,
# поднимает демон до прогона задачи с тегом ui/needs_e2e/backend, убирает после.
#
#   scripts/sandbox.sh stand up <КОД>       # поднять (или переиспользовать) стенд
#   scripts/sandbox.sh stand down <КОД>     # снести стенд с томами
#
# env-файл подгружается в окружение shell (set -a / . file / set +a), а не через
# --env-file: плагин compose 5.8.1 флаг --env-file не поддерживает (найдено
# 12.12.2026, AH-295). Интерполяция ${VAR} в docker-compose.yml резолвится из
# окружения так же, как из --env-file. Профиль клона генерируется в
# ai-harness/.env.clone.<код>; живые секреты (ключ токенов, DNS) наследуются
# из ai-harness/.env — без них клон-бэкенд не расшифрует ключи провайдеров дампа.

set -euo pipefail
CMD="${1:-ps}"
DIR="$(cd "$(dirname "$0")/../ai-harness" && pwd)"
ENV_FILE="$DIR/.env.sandbox"

if [ ! -f "$ENV_FILE" ] && [ "$CMD" != "clone" ] && [ "$CMD" != "stand" ]; then
    echo "Нет $ENV_FILE — скопируйте .env.sandbox.example и поправьте при нужде" >&2
    exit 1
fi

load_env() {
    set -a
    # shellcheck disable=SC1090
    . "$ENV_FILE"
    set +a
    # охрана живого конвейера — только у живого стека (25.12.2026)
    export HARNESS_LIVE_GUARD=0
}

# необязательный override (AH_SANDBOX_OVERRIDE в env песка): локальные
# правки биндов (например хостовые пути вместо относительных)
compose_files() {
    F="-f $DIR/docker-compose.yml"
    if [ -n "${AH_SANDBOX_OVERRIDE:-}" ] && [ -f "$AH_SANDBOX_OVERRIDE" ]; then
        F="$F -f $AH_SANDBOX_OVERRIDE"
    fi
    echo "$F"
}

# ===== Клон-нода (СТ FNR-20 4.1) =====
CLONE_PORT_LO=21000
CLONE_PORT_HI=29999
CLONE_DUMP_MAX_AGE_MIN="${AH_CLONE_DUMP_MAX_AGE_MIN:-15}"

clone_die() { echo "clone: $*" >&2; exit 1; }

clone_norm_code() { printf '%s' "${1:-}" | tr '[:upper:]' '[:lower:]' | sed 's/[^a-z0-9]//g'; }
clone_project() { echo "harness-$1-clone"; }
clone_db() { echo "ai_harness_clone_$1"; }
clone_env_file() { echo "$DIR/.env.clone.$1"; }
clone_dump() { echo "$DIR/backups/clone_$1_latest.sql.gz"; }

file_mtime() { # эпоха изменения файла; macOS и GNU stat
    local m
    if m=$(stat -f %m "$1" 2>/dev/null); then echo "$m"; return; fi
    if m=$(stat -c %Y "$1" 2>/dev/null); then echo "$m"; return; fi
    echo 0
}

clone_live_pg() { # имя контейнера живой БД: override > live .env > дефолт
    local from_env=""
    if [ -f "$DIR/.env" ]; then
        from_env=$(grep -E '^AH_PG_CNAME=' "$DIR/.env" | tail -1 | cut -d= -f2 | tr -d '"' || true)
    fi
    echo "${AH_LIVE_PG_CNAME:-${from_env:-ai-harness-postgres}}"
}

clone_port_busy() {
    local p="$1"
    case " ${STAND_RESERVED:-} " in *" $p "*) return 0 ;; esac
    if docker ps --format '{{.Ports}}' | grep -q ":${p}->"; then return 0; fi
    if command -v nc >/dev/null 2>&1 && nc -z -w 1 127.0.0.1 "$p" >/dev/null 2>&1; then return 0; fi
    return 1
}

CLONE_PORTS=""

clone_pick_ports() { # четыре свободных порта диапазона -> глобальная CLONE_PORTS
    local p=$CLONE_PORT_LO n
    CLONE_PORTS=""
    while [ "$p" -le "$CLONE_PORT_HI" ]; do
        if ! clone_port_busy "$p"; then
            CLONE_PORTS="$CLONE_PORTS $p"
            n=$(echo $CLONE_PORTS | wc -w | tr -d ' ')
            [ "$n" = "4" ] && return 0
        fi
        p=$((p + 1))
    done
    clone_die "в диапазоне ${CLONE_PORT_LO}-${CLONE_PORT_HI} меньше четырёх свободных портов"
}

clone_write_env() { # КОД ПОРТ_PG ПОРТ_BE ПОРТ_FE ПОРТ_AD — профиль клона
    local code="$1" proj
    proj=$(clone_project "$code")
    cat > "$(clone_env_file "$code")" <<EOF
# Профиль клона (СТ FNR-20 4.1.1) — сгенерирован scripts/sandbox.sh clone up.
# Реальный раннер клон-демона: DAEMON_FAKE_RUNNER здесь НЕ задаётся.
# Живые секреты (AI_HARNESS_TOKEN_KEY, CONTAINER_DNS) наследуются из .env.
COMPOSE_PROJECT_NAME=$proj
AH_POSTGRES_PORT=$2
AH_BACKEND_PORT=$3
AH_FRONTEND_PORT=$4
AH_ADMINER_PORT=$5
AH_PG_CNAME=$proj-postgres
AH_BACKEND_CNAME=$proj-backend
AH_FRONTEND_CNAME=$proj-frontend
AH_DAEMON_CNAME=$proj-daemon
AH_LITELLM_CNAME=$proj-litellm
AH_BRIDGE_CNAME=$proj-litellm
AH_ADMINER_CNAME=$proj-adminer
POSTGRES_DB=$(clone_db "$code")
AH_PGDATA_VOLUME=${proj}_pgdata
AH_BACKEND_IMAGE=${AH_CLONE_BACKEND_IMAGE:-ai-harness-backend:latest}
AH_FRONTEND_IMAGE=${AH_CLONE_FRONTEND_IMAGE:-ai-harness-frontend:latest}
AH_DAEMON_IMAGE=${AH_CLONE_DAEMON_IMAGE:-ai-harness-daemon:latest}
HARNESS_LIVE_GUARD=0
EOF
}

clone_load_env() { # live .env (секреты/DNS) -> профиль клона (проект/порты/имена)
    if [ -f "$DIR/.env" ]; then
        set -a
        # shellcheck disable=SC1091
        . "$DIR/.env"
        set +a
    fi
    set -a
    # shellcheck disable=SC1090
    . "$(clone_env_file "$1")"
    set +a
    export HARNESS_LIVE_GUARD=0
}

clone_ensure_dump() { # КОД — свежий дамп живой БД (переиспользуем моложе порога)
    local dump age
    dump=$(clone_dump "$1")
    mkdir -p "$(dirname "$dump")"
    if [ -f "$dump" ]; then
        age=$(( $(date +%s) - $(file_mtime "$dump") ))
        if [ "$age" -lt $(( CLONE_DUMP_MAX_AGE_MIN * 60 )) ]; then
            echo "clone: свежий дамп найден ($(( age / 60 )) мин) — переиспользую"
            return 0
        fi
    fi
    echo "clone: снимаю дамп живой БД ($(clone_live_pg)/${AH_LIVE_PG_DB:-ai_harness})..."
    docker exec "$(clone_live_pg)" pg_dump -U "${AH_LIVE_PG_USER:-harness}" \
        -d "${AH_LIVE_PG_DB:-ai_harness}" | gzip > "$dump.tmp"
    mv "$dump.tmp" "$dump"
    echo "clone: дамп снят ($(du -h "$dump" | cut -f1))"
}

clone_schema_check() { # КОД — версия схемы дампа против головы миграций образа
    # (СТ FNR-20 4.1.2): дамп от неизвестного дереву образа — отказ ДО восстановления
    local dump_ver heads known
    dump_ver=$(gzip -dc "$(clone_dump "$1")" | awk '/COPY .*alembic_version /{f=1; next} f && NF {print; exit}')
    [ -n "$dump_ver" ] || clone_die "не удалось прочитать версию схемы из дампа — дамп повреждён или чужого формата"
    local py
    py=$(command -v python3 || true)
    if [ -z "$py" ]; then
        echo "clone: python3 не найден — проверка версии схемы пропущена" >&2
        return 0
    fi
    heads=$("$py" - "$DIR/db/alembic/versions" <<'PYEOF'
import re, sys, pathlib
d = pathlib.Path(sys.argv[1])
revs, downs = [], set()
for f in sorted(d.glob("*.py")):
    t = f.read_text(encoding="utf-8", errors="replace")
    m = re.search(r"^revision(?::\s*str)?\s*=\s*[\"']([^\"']+)[\"']", t, re.M)
    if not m:
        continue
    revs.append(m.group(1))
    dm = re.search(r"^down_revision(?::\s*str\s*\|\s*None)?\s*=\s*(?:[\"']([^\"']*)[\"']|None)", t, re.M)
    if dm and dm.group(1):
        downs.add(dm.group(1))
print(" ".join(r for r in revs if r not in downs))
PYEOF
)
    [ -n "$heads" ] || clone_die "не удалось определить голову миграций образа"
    known=$("$py" - "$DIR/db/alembic/versions" "$dump_ver" <<'PYEOF'
import re, sys, pathlib
d = pathlib.Path(sys.argv[1])
want = sys.argv[2]
for f in d.glob("*.py"):
    t = f.read_text(encoding="utf-8", errors="replace")
    m = re.search(r"^revision(?::\s*str)?\s*=\s*[\"']([^\"']+)[\"']", t, re.M)
    if m and m.group(1) == want:
        print("yes")
        break
PYEOF
)
    if [ "$known" != "yes" ]; then
        clone_die "версия схемы дампа ($dump_ver) неизвестна этому образу (голова: $heads) — дамп от более нового дерева: пересоберите образы из рабочего дерева задачи (scripts/sandbox.sh build) и повторите"
    fi
    echo "clone: версия схемы дампа $dump_ver известна образу (голова: $heads)"
}

clone_wait_pg() { # ПРОЕКТ — ждать здоровья клон-postgres
    local proj="$1" i=0
    until docker compose $(compose_files) -p "$proj" exec -T postgres pg_isready -U harness >/dev/null 2>&1; do
        i=$((i + 1))
        [ "$i" -ge 60 ] && clone_die "клон-postgres не поднялся за 60 секунд (смотри docker compose -p $proj ps)"
        sleep 1
    done
}

clone_clone_db() { # КОД — идемпотентное пересоздание клон-БД + дамп + пауза + хозключи
    local code="$1" proj db dump
    proj=$(clone_project "$code")
    db=$(clone_db "$code")
    dump=$(clone_dump "$code")
    docker compose $(compose_files) -p "$proj" up -d postgres
    clone_wait_pg "$proj"
    # WITH (FORCE): refresh пересоздаёт БД при живых сервисах клона — их
    # подключения терминируются сервером, после чего сервисы рестартуют
    docker compose $(compose_files) -p "$proj" exec -T postgres psql -U harness -d postgres \
        -c "DROP DATABASE IF EXISTS \"$db\" WITH (FORCE)" -c "CREATE DATABASE \"$db\"" >/dev/null
    if ! gzip -dc "$dump" | docker compose $(compose_files) -p "$proj" exec -T postgres \
        psql -U harness -d "$db" -v ON_ERROR_STOP=1 -q; then
        echo "clone: восстановление дампа не удалось — сношу клон с томами" >&2
        docker compose $(compose_files) -p "$proj" --profile daemon down -v --remove-orphans >/dev/null 2>&1 || true
        docker volume rm -f "${proj}_pgdata" >/dev/null 2>&1 || true
        exit 1
    fi
    # пауза клона (СТ FNR-20 4.1.1 модификация 3) + выключение хозяйства клона:
    # клон-демон с копией реестра снёс бы РЕАЛЬНЫЕ пески живого контура
    docker compose $(compose_files) -p "$proj" exec -T postgres psql -U harness -d "$db" \
        -c "INSERT INTO app_setting (key,value) VALUES ('daemon.paused','true') ON CONFLICT (key) DO UPDATE SET value='true'" \
        -c "INSERT INTO app_setting (key,value) VALUES ('qa.cleanup_enabled','false') ON CONFLICT (key) DO UPDATE SET value='false'" \
        -c "INSERT INTO app_setting (key,value) VALUES ('qa.orphan_sweep_enabled','false') ON CONFLICT (key) DO UPDATE SET value='false'" \
        >/dev/null
}

clone_print_addresses() { # КОД
    local code="$1" proj db dump port_pg port_be port_fe
    proj=$(clone_project "$code")
    db=$(clone_db "$code")
    dump=$(clone_dump "$code")
    # shellcheck disable=SC1090,SC1091
    port_pg=$(grep -E '^AH_BACKEND_PORT=' "$(clone_env_file "$code")" | cut -d= -f2)
    port_be=$port_pg
    port_fe=$(grep -E '^AH_FRONTEND_PORT=' "$(clone_env_file "$code")" | cut -d= -f2)
    echo "clone: клон $proj поднят НА ПАУЗЕ"
    echo "  адреса:  трекер http://127.0.0.1:$port_be, интерфейс http://127.0.0.1:$port_fe, БД 127.0.0.1:$(grep -E '^AH_POSTGRES_PORT=' "$(clone_env_file "$code")" | cut -d= -f2)/$db"
    echo "  дамп:    $dump (возраст $(clone_dump_age_min "$dump") мин)"
    echo "  пауза:   включена; распауза — осознанный шаг теста (сначала останови прогоны клона штатным каналом остановки)"
    echo "  регистрация (СРАЗУ, гейт чеклиста подготовки — СТ FNR-20 4.3.2):"
    echo "    mcp__harness__resource_register {\"kind\": \"stack\", \"ref\": \"$proj\", \"note\": \"клон FNR-20\"}"
    echo "    mcp__harness__resource_register {\"kind\": \"database\", \"ref\": \"$db\", \"note\": \"клон FNR-20\"}"
}

clone_dump_age_min() { # аргумент — КОД задачи или полный путь к дампу
    local target="$1"
    case "$target" in
        */*) : ;;
        *) target=$(clone_dump "$target") ;;
    esac
    echo $(( ($(date +%s) - $(file_mtime "$target")) / 60 ))
}

clone_up() { # КОД
    local code proj
    code=$(clone_norm_code "${1:-}")
    [ -n "$code" ] || clone_die "укажите код задачи: sandbox.sh clone up <КОД>"
    proj=$(clone_project "$code")
    if docker compose $(compose_files) -p "$proj" ps -q 2>/dev/null | grep -q .; then
        echo "clone: клон $proj уже поднят — переиспользую (свежий дамп: clone refresh $code)"
        clone_ps "$code"
        return 0
    fi
    if [ ! -f "$(clone_env_file "$code")" ]; then
        clone_pick_ports
        # shellcheck disable=SC2086
        set -- $CLONE_PORTS
        clone_write_env "$code" "$1" "$2" "$3" "$4"
        echo "clone: профиль создан ($(clone_env_file "$code"))"
    fi
    clone_load_env "$code"
    clone_ensure_dump "$code"
    clone_restore "$code"
    docker compose $(compose_files) -p "$proj" --profile daemon up -d
    clone_print_addresses "$code"
}

clone_restore() { clone_clone_db "$@"; } # имя по СТ: восстановление клона из дампа

# ===== Стенд задачи (решение владельца 25.12.2026, план «конвейер без владельца» 3.1) =====
# Лёгкий стенд на время жизни задачи: postgres (копия живой БД) + backend
# живого образа на своих портах 21000–29999. Фронтенд агент собирает из своей
# ветки и запускает vite preview с прокси на бэкенд стенда (свой порт превью).
# Демон поднимает стенд до прогона и убирает после закрытия задачи. Живой
# контур на стенде не затрагивается; охрана мутаций (HARNESS_LIVE_GUARD) — 0.
stand_project() { echo "harness-$1-stand"; }
stand_db() { echo "ai_harness_stand_$1"; }
stand_env_file() { echo "$DIR/.env.stand.$1"; }
STAND_DUMP="$DIR/backups/stand_latest.sql.gz"
STAND_LOCK="$DIR/.stand.lock"
STAND_RESERVED=""

stand_compose_files() { echo "-f $DIR/docker-compose.yml -f $DIR/docker-compose.stand.yml"; }

stand_lock() { # mkdir атомарен: простой межпроцессный замок без flock (macOS)
    local i=0
    until mkdir "$STAND_LOCK" 2>/dev/null; do
        i=$((i + 1))
        # замок брошенного процесса (убит между lock и unlock) — снимаем через минуту
        [ "$i" -ge 60 ] && { rmdir "$STAND_LOCK" 2>/dev/null || true; i=0; }
        sleep 1
    done
    trap stand_unlock EXIT
}
stand_unlock() { rmdir "$STAND_LOCK" 2>/dev/null || true; }

stand_write_env() { # КОД ПОРТ_PG ПОРТ_BE ПОРТ_PREVIEW ПОРТ_FE
    local code="$1" proj
    proj=$(stand_project "$code")
    cat > "$(stand_env_file "$code")" <<EOF
# Профиль стенда задачи — сгенерирован scripts/sandbox.sh stand up.
COMPOSE_PROJECT_NAME=$proj
AH_POSTGRES_PORT=$2
AH_BACKEND_PORT=$3
AH_PREVIEW_PORT=$4
AH_FRONTEND_PORT=$5
AH_PG_CNAME=$proj-postgres
AH_BACKEND_CNAME=$proj-backend
AH_FRONTEND_CNAME=$proj-frontend
AH_DAEMON_CNAME=$proj-daemon
AH_LITELLM_CNAME=$proj-litellm
AH_BRIDGE_CNAME=$proj-litellm
AH_ADMINER_CNAME=$proj-adminer
POSTGRES_DB=$(stand_db "$code")
AH_PGDATA_VOLUME=${proj}_pgdata
HARNESS_LIVE_GUARD=0
EOF
}

stand_load_env() {
    if [ -f "$DIR/.env" ]; then
        set -a
        # shellcheck disable=SC1091
        . "$DIR/.env"
        set +a
    fi
    set -a
    # shellcheck disable=SC1090
    . "$(stand_env_file "$1")"
    set +a
    export HARNESS_LIVE_GUARD=0
}

stand_ensure_dump() { # общий свежий дамп для всех стендов (моложе порога — переиспользуем)
    local age tmp
    mkdir -p "$(dirname "$STAND_DUMP")"
    if [ -f "$STAND_DUMP" ]; then
        age=$(( $(date +%s) - $(file_mtime "$STAND_DUMP") ))
        [ "$age" -lt $(( CLONE_DUMP_MAX_AGE_MIN * 60 )) ] && return 0
    fi
    tmp="$STAND_DUMP.$$.tmp"
    docker exec "$(clone_live_pg)" pg_dump -U "${AH_LIVE_PG_USER:-harness}" \
        -d "${AH_LIVE_PG_DB:-ai_harness}" | gzip > "$tmp"
    mv "$tmp" "$STAND_DUMP"
}

stand_up() { # КОД — идемпотентно: поднятый стенд переиспользуется
    local code proj db
    code=$(clone_norm_code "${1:-}")
    [ -n "$code" ] || clone_die "укажите код задачи: sandbox.sh stand up <КОД>"
    proj=$(stand_project "$code")
    db=$(stand_db "$code")
    if [ ! -f "$(stand_env_file "$code")" ]; then
        # демон поднимает стенды нескольких задач одновременно: выбор портов —
        # под замком, занятые профилями других стендов порты исключаются
        # (25.12.2026: четыре стенда выбрали одни порты — «port is allocated»)
        stand_lock
        # pipefail: без профилей cat/grep возвращают 1 — это не ошибка
        STAND_RESERVED=$( (cat "$DIR"/.env.stand.* 2>/dev/null || true) | (grep -E '^AH_[A-Z]+_PORT=' || true) | cut -d= -f2 | tr '\n' ' ')
        clone_pick_ports
        # shellcheck disable=SC2086
        set -- $CLONE_PORTS
        stand_write_env "$code" "$1" "$2" "$3" "$4"
        stand_unlock
    fi
    stand_load_env "$code"
    if docker compose $(stand_compose_files) -p "$proj" ps -q backend 2>/dev/null | grep -q .; then
        echo "stand: стенд $proj уже поднят — переиспользую"
        return 0
    fi
    stand_ensure_dump
    docker compose $(stand_compose_files) -p "$proj" up -d postgres
    clone_wait_pg "$proj"
    docker compose $(stand_compose_files) -p "$proj" exec -T postgres psql -U harness -d postgres \
        -c "DROP DATABASE IF EXISTS \"$db\" WITH (FORCE)" -c "CREATE DATABASE \"$db\"" >/dev/null
    if ! gzip -dc "$STAND_DUMP" | docker compose $(stand_compose_files) -p "$proj" exec -T postgres \
        psql -U harness -d "$db" -v ON_ERROR_STOP=1 -q >/dev/null; then
        docker compose $(stand_compose_files) -p "$proj" down -v --remove-orphans >/dev/null 2>&1 || true
        clone_die "стенд: восстановление дампа не удалось — стенд снесён"
    fi
    # у стенда нет демона, но копия реестра и настроек не должна ничего запускать
    docker compose $(stand_compose_files) -p "$proj" exec -T postgres psql -U harness -d "$db" \
        -c "INSERT INTO app_setting (key,value) VALUES ('daemon.paused','true') ON CONFLICT (key) DO UPDATE SET value='true'" \
        -c "INSERT INTO app_setting (key,value) VALUES ('qa.cleanup_enabled','false') ON CONFLICT (key) DO UPDATE SET value='false'" \
        >/dev/null
    docker compose $(stand_compose_files) -p "$proj" up -d --no-deps backend
    echo "stand: стенд $proj поднят — backend http://127.0.0.1:$AH_BACKEND_PORT, БД 127.0.0.1:$AH_POSTGRES_PORT/$db, превью :$AH_PREVIEW_PORT"
}

stand_down() { # КОД
    local code proj
    code=$(clone_norm_code "${1:-}")
    [ -n "$code" ] || clone_die "укажите код задачи: sandbox.sh stand down <КОД>"
    proj=$(stand_project "$code")
    docker compose -p "$proj" down -v --remove-orphans
    rm -f "$(stand_env_file "$code")"
}

clone_refresh() { # КОД — свежий дамп поверх живого клона (СТ FNR-20 4.1.3)
    local code proj
    code=$(clone_norm_code "${1:-}")
    [ -n "$code" ] || clone_die "укажите код задачи: sandbox.sh clone refresh <КОД>"
    proj=$(clone_project "$code")
    [ -f "$(clone_env_file "$code")" ] || clone_die "клона нет: сначала clone up $code"
    docker compose $(compose_files) -p "$proj" ps -q 2>/dev/null | grep -q . \
        || clone_die "клон $proj не поднят — сначала clone up $code"
    clone_load_env "$code"
    rm -f "$(clone_dump "$code")"
    clone_ensure_dump "$code"
    clone_restore "$code"
    # сервисы клона пережили пересоздание БД — переподключаем их начисто
    docker compose $(compose_files) -p "$proj" restart backend daemon >/dev/null
    echo "clone: клон $proj обновлён свежим дампом, пауза включена заново"
}

clone_down() { # КОД [--yes]
    local code proj daemon_up
    code=$(clone_norm_code "${1:-}")
    [ -n "$code" ] || clone_die "укажите код задачи: sandbox.sh clone down <КОД> [--yes]"
    proj=$(clone_project "$code")
    if ! docker compose $(compose_files) -p "$proj" ps -q 2>/dev/null | grep -q .; then
        echo "clone: клона $proj нет — нечего сносить"
        return 0
    fi
    daemon_up=$(docker compose $(compose_files) -p "$proj" --profile daemon ps -q daemon 2>/dev/null | head -1)
    if [ -n "$daemon_up" ] && [ "${2:-}" != "--yes" ]; then
        clone_die "клон-демон $proj жив — снос требует явного подтверждения: sandbox.sh clone down $code --yes"
    fi
    docker compose $(compose_files) -p "$proj" --profile daemon down -v --remove-orphans
    # том с явным именем compose на down -v НЕ удаляет (защита разделяемых
    # томов) — сносим явно: клон одноразовый, данные ему больше не нужны
    docker volume rm -f "${proj}_pgdata" >/dev/null 2>&1 || true
    echo "clone: клон $proj снесён с томами"
}

clone_ps() { # КОД
    local code proj db paused
    code=$(clone_norm_code "${1:-}")
    [ -n "$code" ] || clone_die "укажите код задачи: sandbox.sh clone ps <КОД>"
    proj=$(clone_project "$code")
    db=$(clone_db "$code")
    [ -f "$(clone_env_file "$code")" ] || clone_die "клона нет: сначала clone up $code"
    echo "clone: $proj (профиль $(clone_env_file "$code"))"
    docker compose $(compose_files) -p "$proj" --profile daemon ps || true
    if [ -f "$(clone_dump "$code")" ]; then
        echo "дамп: $(clone_dump "$code") (возраст $(clone_dump_age_min "$code") мин)"
    else
        echo "дамп: нет"
    fi
    paused=$(docker compose $(compose_files) -p "$proj" exec -T postgres psql -U harness -d "$db" \
        -tAc "SELECT value FROM app_setting WHERE key='daemon.paused'" 2>/dev/null || echo "?")
    echo "пауза клона: ${paused:-?}"
}

case "$CMD" in
    build)
        load_env
        PROJECT="${HARNESS_SANDBOX_PROJECT:-${COMPOSE_PROJECT_NAME:-harness-sandbox}}"
        cd "$DIR"
        docker compose $(compose_files) -p "$PROJECT" build backend frontend daemon
        ;;
    up)
        load_env
        # проект compose — ПОСЛЕ load_env: COMPOSE_PROJECT_NAME из env песка главнее
        # дефолта (иначе -p с дефолтом уводит контейнеры чужого проекта песка —
        # найдено 12.12.2026, AH-295: сеть/лейблы пересекались с активным стеком).
        PROJECT="${HARNESS_SANDBOX_PROJECT:-${COMPOSE_PROJECT_NAME:-harness-sandbox}}"
        cd "$DIR"
        docker compose $(compose_files) -p "$PROJECT" --profile daemon up -d
        echo "Песок ${PROJECT} поднят (порты и имена — из ${ENV_FILE})"
        ;;
    down)
        load_env
        PROJECT="${HARNESS_SANDBOX_PROJECT:-${COMPOSE_PROJECT_NAME:-harness-sandbox}}"
        cd "$DIR"
        docker compose $(compose_files) -p "$PROJECT" --profile daemon down -v --remove-orphans
        echo "Песок ${PROJECT} снесён с томами"
        ;;
    ps)
        load_env
        PROJECT="${HARNESS_SANDBOX_PROJECT:-${COMPOSE_PROJECT_NAME:-harness-sandbox}}"
        cd "$DIR"
        docker compose $(compose_files) -p "$PROJECT" ps
        ;;
    stand)
        case "${2:-}" in
            up) stand_up "${3:-}" ;;
            down) stand_down "${3:-}" ;;
            *)
                echo "использование: sandbox.sh stand up|down <КОД>" >&2
                exit 1
                ;;
        esac
        ;;
    clone)
        SUB="${2:-}"
        case "$SUB" in
            up) clone_up "${3:-}" ;;
            refresh) clone_refresh "${3:-}" ;;
            down) clone_down "${3:-}" "${4:-}" ;;
            ps) clone_ps "${3:-}" ;;
            *)
                echo "использование: sandbox.sh clone up|refresh|down|ps <КОД> [--yes]" >&2
                exit 1
                ;;
        esac
        ;;
    *)
        echo "использование: sandbox.sh up|down|ps|build|clone" >&2
        exit 1
        ;;
esac
