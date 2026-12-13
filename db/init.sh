#!/usr/bin/env bash
# Ручной прогон init-скриптов (Docker выполняет их автоматически при пустом volume).
set -euo pipefail

DIR="${1:-/docker-entrypoint-initdb.d}"
DB="${POSTGRES_DB:-esports}"
USER="${POSTGRES_USER:-db_user}"
export PGPASSWORD="${POSTGRES_PASSWORD:-1111}"
HOST="${PGHOST:-localhost}"

for file in \
  "$DIR/01_schema.sql" \
  "$DIR/02_seed.sql" \
  "$DIR/03_triggers.sql" \
  "$DIR/04_proc.sql" \
  "$DIR/05_api.sql"
do
  echo "Applying $file"
  psql -h "$HOST" -v ON_ERROR_STOP=1 -U "$USER" -d "$DB" -f "$file"
done

echo "Database initialized successfully!"
