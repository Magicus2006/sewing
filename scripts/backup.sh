#!/bin/sh
# Ежедневная копия базы, хранится 30 дней. Запуск из каталога проекта.
set -e
DIR="${BACKUP_DIR:-/var/backups/shveya}"
mkdir -p "$DIR"
. ./.env
docker compose exec -T db pg_dump -U "$POSTGRES_USER" "$POSTGRES_DB" | gzip > "$DIR/db-$(date +%F).sql.gz"
find "$DIR" -name 'db-*.sql.gz' -mtime +30 -delete
