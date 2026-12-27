#!/usr/bin/env bash
# Бэкап postgres в дамп (gzip). Раньше стратегии резервного копирования не
# было вовсе — named volume при порче терялся безвозвратно (анализ 11.11.2026).
# Использование: scripts/backup.sh [файл-назначения]
# Восстановление: cat <файл>.sql.gz | docker compose exec -T postgres \
#   psql -U harness -d ai_harness   (на ПУСТУЮ базу; живую не перезаписывать!)
# FNR-22 4.3.1 п.10: рядом с дампом — архив хранилищ вложений проектов
# (<путь проекта>/.harness/attachments, вне git): <дамп>_attachments.tar.gz.
# Восстановление: tar -xzf <архив> -C /   (пути в архиве — от корня диска).
set -euo pipefail
cd "$(dirname "$0")/.."
OUT="${1:-backups/ai_harness_$(date +%Y%m%d_%H%M%S).sql.gz}"
mkdir -p "$(dirname "$OUT")"
PGUSER_="${POSTGRES_USER:-harness}"
PGDB_="${POSTGRES_DB:-ai_harness}"
docker compose exec -T postgres pg_dump -U "$PGUSER_" -d "$PGDB_" | gzip > "$OUT"
echo "дамп: $OUT ($(du -h "$OUT" | cut -f1))"

ATT_OUT="${OUT%.sql.gz}_attachments.tar.gz"
LIST="$(mktemp)"
trap 'rm -f "$LIST"' EXIT
docker compose exec -T postgres psql -U "$PGUSER_" -d "$PGDB_" -At \
  -c "SELECT path FROM project WHERE path IS NOT NULL AND path <> ''" |
  while IFS= read -r proj; do
    proj="${proj%$'\r'}"
    case "$proj" in "~"/*) proj="$HOME/${proj#"~/"}" ;; esac
    dir="${proj%/}/.harness/attachments"
    if [ -d "$dir" ]; then printf '%s\n' "${dir#/}" >> "$LIST"; fi
  done
if [ -s "$LIST" ]; then
  tar -czf "$ATT_OUT" -C / -T "$LIST"
  echo "вложения: $ATT_OUT ($(du -h "$ATT_OUT" | cut -f1))"
else
  echo "вложения: хранилищ нет — архив не создан"
fi
