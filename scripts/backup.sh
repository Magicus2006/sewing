#!/usr/bin/env bash
# Ежедневная копия базы, хранится 30 дней. Запуск из каталога проекта.
set -euo pipefail
umask 077
DIR="${BACKUP_DIR:-/var/backups/shveya}"
mkdir -p "$DIR"
. ./.env
tmp="$(mktemp "$DIR/.db-XXXXXX")"
trap 'rm -f -- "$tmp"' EXIT
docker compose exec -T db pg_dump -U "$POSTGRES_USER" "$POSTGRES_DB" | gzip > "$tmp"
gzip -t "$tmp"
mv -- "$tmp" "$DIR/db-$(date +%F).sql.gz"
find "$DIR" -name 'db-*.sql.gz' -mtime +30 -delete
