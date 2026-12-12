#!/usr/bin/env bash
# Logical backup of the catalogue database for the Compose deployment, then a restore
# drill: the dump is restored into a throwaway database on the same server and its row
# counts are compared with the live database at dump time. A backup that has not been
# restored is not counted as a backup.
#
#   scripts/db-backup.sh                # writes backups/<UTC timestamp>.dump
#   BACKUP_DIR=/mnt/backups scripts/db-backup.sh
#
# Production uses the managed database's continuous WAL archiving / point-in-time
# recovery instead (docs/DISASTER_RECOVERY.md); this script is the Compose fallback and
# the source of a scheduled job's RPO there (RPO = the schedule interval).
#
# Objects are not in the dump: they live in the versioned bucket, and every asset row
# pins its object version. The search index is derived data, rebuilt from PostgreSQL.
set -euo pipefail
cd "$(dirname "$0")/.."

BACKUP_DIR="${BACKUP_DIR:-backups}"
SERVICE="${POSTGRES_SERVICE:-postgres}"
# Credentials are read inside the container from its own environment; nothing is printed.
PSQL='psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -At'
TABLES="tenants users assets transformations transformation_inputs transformation_outputs lineage_closure pipeline_executions"
stamp="$(date -u +%Y%m%dT%H%M%SZ)"
mkdir -p "$BACKUP_DIR"
out="$BACKUP_DIR/$stamp.dump"

counts() { # counts <database>
  local db="$1" sql=""
  for t in $TABLES; do sql="$sql select '$t', count(*) from $t union all"; done
  docker compose exec -T "$SERVICE" sh -c "$PSQL -d $db -F= -c \"${sql% union all}\""
}

# pg_dump exports one consistent snapshot. The live counts are read just after it, so a
# restored table may hold fewer rows than live (writes in between), never more. Only
# tables that are never pruned are compared (events and sessions are trimmed by retention).
echo "dumping to $out"
docker compose exec -T "$SERVICE" sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc --no-owner' > "$out.partial"
mv "$out.partial" "$out"
live="$(counts '"$POSTGRES_DB"')"

drill="restore_drill_$(echo "$stamp" | tr '[:upper:]' '[:lower:]')"
echo "restore drill into $drill"
docker compose exec -T "$SERVICE" sh -c "createdb -U \"\$POSTGRES_USER\" $drill"
trap 'docker compose exec -T "$SERVICE" sh -c "dropdb -U \"\$POSTGRES_USER\" --if-exists $drill" >/dev/null' EXIT
docker compose exec -T "$SERVICE" sh -c "pg_restore -U \"\$POSTGRES_USER\" -d $drill --no-owner --exit-on-error" < "$out"
restored="$(counts "$drill")"

echo "table counts (live at dump end | restored):"
paste -d'|' <(echo "$live") <(echo "$restored")
# Writes may land between the dump's snapshot and the live count: restored ≤ live.
while IFS='=' read -r table n; do
  r="$(echo "$restored" | awk -F= -v t="$table" '$1==t {print $2}')"
  if [ -z "$r" ] || [ "$r" -gt "$n" ]; then echo "restore drill FAILED for $table: restored=$r live=$n" >&2; exit 1; fi
done <<< "$live"
docker compose exec -T "$SERVICE" sh -c "$PSQL -d $drill -c 'select count(*) from alembic_version'" >/dev/null
echo "backup verified: $out ($(du -h "$out" | cut -f1))"
