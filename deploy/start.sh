#!/bin/bash
# Starts Odoo, only after "i360 restore" finished the database. Until then it waits, so Odoo never
# creates an empty database with the default admin password.
set -euo pipefail
export PGHOST="$HOST" PGUSER="$USER" PGPASSWORD="$PASSWORD"
until [ "$(psql -d odoo -Atc "SELECT value FROM ir_config_parameter WHERE key = 'i360.ready'" 2>/dev/null)" = 1 ]; do
    echo "No restored database yet. Run: i360 <prod|test> restore <backup.zip>"
    sleep 10
done
# A test copy never runs unless it was neutralized (no real mail, payments or bank sync).
if [ "$ENV_NAME" != prod ] && [ "$(psql -d odoo -Atc "SELECT value FROM ir_config_parameter WHERE key = 'database.is_neutralized'")" != True ]; then
    echo "Refusing to start: this is a test environment and its database is not neutralized." >&2
    sleep 60
    exit 1
fi
# hold (production before go-live) keeps scheduled jobs off
CRON=1
[ "$MODE" = live ] || CRON=0
exec /entrypoint.sh odoo -d odoo --db-filter='^odoo$' --workers="$ODOO_WORKERS" --max-cron-threads="$CRON"
