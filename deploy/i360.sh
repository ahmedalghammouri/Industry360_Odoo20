#!/bin/bash
# Odoo.sh-style commands for one environment: prod, test or community (no Enterprise). deploy/setup.sh installs it on the server as "i360":
#   i360 prod|test status              containers, branch, mode and backups
#   i360 prod|test logs                follow the Odoo log
#   i360 prod|test shell               Odoo shell
#   i360 prod|test psql                SQL console
#   i360 prod|test restart
#   i360 prod|test backup              backup now (database + files), same format as Odoo.sh
#   i360 prod|test restore FILE.zip    replace the database and files with a backup
#   i360 prod|test deploy              deploy the newest commit of the branch (a timer does this every minute)
#   i360 prod|test update MODULES      update modules by hand, for example: update sale,account
#   i360 test empty                  new test database: the apps of production, no records
#   i360 test refresh                  replace test with a neutralized copy of production
#   i360 prod live|hold                scheduled jobs and outgoing mail on | off
set -euo pipefail

ROOT="${I360_ROOT:-/opt/industry360}"
usage() { sed -n '2,14p' "$0"; exit 1; }
die() { echo "ERROR: $*" >&2; exit 1; }
say() { echo "[$(date '+%F %T')] $*"; }

ENVN="${1:-}"; CMD="${2:-status}"; ARG="${3:-}"
[[ "$ENVN" =~ ^(prod|test|community)$ ]] || usage
DIR="$ROOT/$ENVN"
[ -f "$DIR/.env" ] || die "$DIR/.env is missing. Run deploy/setup.sh first."
cd "$DIR"
get() { sed -n "s/^$1=//p" .env | tail -1; }
[ "$(get ENV_NAME)" = "$ENVN" ] || die "$DIR/.env belongs to another environment."
BRANCH="$(get BRANCH)"; DOMAIN="$(get APP_DOMAIN)"; BACKUPS="$(get BACKUP_DIR)"
[ -n "$BACKUPS" ] || die "BACKUP_DIR is empty in $DIR/.env"
FAILED="$ROOT/.$ENVN.failed"

dc() { docker compose --env-file .env "$@"; }
db() { dc exec -T db "$@"; }
sql() { db psql -U odoo -d "${2:-odoo}" -v ON_ERROR_STOP=1 -qAtc "$1" </dev/null; }
tool() { dc --profile tool run --rm -T --no-deps "$@"; }
exists() { [ "$(sql "SELECT 1 FROM pg_database WHERE datname = '$1'" postgres)" = 1 ]; }
drop() { db dropdb -U odoo --if-exists --force "$1" </dev/null; }
build() { dc build -q odoo >/dev/null || die "the Odoo image did not build (requirements.txt?)"; }
db_up() { dc up -d --wait db >/dev/null 2>&1 || die "the database container does not start"; }

# one command at a time in each environment
lock() {
    exec 9>"$ROOT/.$ENVN.lock"
    if [ "${1:-}" = nowait ]; then flock -n 9 || exit 0
    else flock -w 900 9 || die "another command is still running for $ENVN"; fi
}

healthy() {
    for _ in $(seq 60); do
        # over the network address, as Traefik does
        dc exec -T odoo sh -c 'curl -fsS -m 10 -o /dev/null "http://$(hostname -i):8069/web/login"' </dev/null 2>/dev/null && return 0
        sleep 3
    done
    return 1
}

pack() {  # pack WORKDIR ZIPNAME
    db pg_dump -U odoo --no-owner --no-privileges -d odoo </dev/null > "$1/dump.sql" || return 1
    mkdir "$1/filestore" || return 1
    tool --entrypoint tar tool -C /var/lib/odoo/filestore/odoo -cf - . </dev/null | tar -xf - -C "$1/filestore" || return 1
    (cd "$1" && zip -qr "$2" dump.sql filestore) || return 1
}

backup() {  # backup LABEL; the path is left in $LAST
    local work name
    mkdir -p "$BACKUPS"; chmod 700 "$BACKUPS"
    name="i360-$ENVN-$(date +%Y-%m-%d_%H%M%S)-$1.zip"
    work="$(mktemp -d "$BACKUPS/.work.XXXXXX")"
    if ! pack "$work" "$work/$name"; then
        rm -rf "${work:?}"
        die "backup failed"
    fi
    mv "$work/$name" "$BACKUPS/$name"
    rm -rf "${work:?}"
    LAST="$BACKUPS/$name"
    say "Backup: $LAST"
}

list() { find "$BACKUPS" -maxdepth 1 -name "i360-$ENVN-*-$1.zip" | sort -r; }
first_per() {  # newest daily backup of each period
    local f d
    list daily | while read -r f; do
        d="$(grep -oE '[0-9]{4}-[0-9]{2}-[0-9]{2}' <<<"${f##*/}")"
        echo "$(date -d "$d" "+$1") $f"
    done | awk -v n="$2" '!s[$1]++ && c++ < n {print $2}'
}
prune() {  # as on Odoo.sh: 7 daily, 4 weekly, 3 monthly. Also 10 before-deploy, 5 manual, 5 before-restore
    local f keep
    [ -d "$BACKUPS" ] || return 0
    keep="$(first_per %F 7; first_per %G-%V 4; first_per %Y-%m 3
            list deploy | awk 'NR<=10'; list manual | awk 'NR<=5'; list restore | awk 'NR<=5')"
    find "$BACKUPS" -maxdepth 1 -name "i360-$ENVN-*.zip" | while read -r f; do
        grep -qxF "$f" <<<"$keep" || { say "Removing old backup ${f##*/}"; rm -f "${f:?}"; }
    done
}

param() {  # param DATABASE KEY VALUE
    sql "INSERT INTO ir_config_parameter (key, value, create_uid, write_uid, create_date, write_date)
         VALUES ('$2', '$3', 1, 1, now(), now()) ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value" "$1"
}
# hold remembers which mail servers were on and switches them off; release switches the same ones on again
mail_hold() {
    sql "INSERT INTO ir_config_parameter (key, value, create_uid, write_uid, create_date, write_date)
         SELECT 'i360.held_mail_servers', COALESCE(string_agg(id::text, ','), '-'), 1, 1, now(), now()
         FROM ir_mail_server WHERE active
         ON CONFLICT (key) DO UPDATE SET value = ir_config_parameter.value || ',' || EXCLUDED.value;
         UPDATE ir_mail_server SET active = false WHERE active" "$1"
}
mail_release() {
    sql "UPDATE ir_mail_server SET active = true WHERE id::text = ANY(string_to_array(
             (SELECT value FROM ir_config_parameter WHERE key = 'i360.held_mail_servers'), ','));
         DELETE FROM ir_config_parameter WHERE key = 'i360.held_mail_servers'"
}

prepare_db() {  # everything the new database needs before Odoo may open it
    db psql -q -U odoo -d odoo_new -v ON_ERROR_STOP=1 < "$1/dump.sql" >/dev/null || return 1
    [ "$(sql "SELECT 1 FROM ir_module_module WHERE name='base' AND latest_version LIKE '20.0%'" odoo_new)" = 1 ] ||
        { echo "This is not an Odoo 20 database." >&2; return 1; }
    if [ "$ENVN" = test ]; then
        say "Neutralizing (no real mail, payments, bank sync or scheduled jobs)"
        tool tool odoo neutralize -d odoo_new </dev/null || return 1
        [ "$(sql "SELECT value FROM ir_config_parameter WHERE key='database.is_neutralized'" odoo_new)" = True ] || return 1
        # its own identity, so Odoo does not see two copies of the production subscription
        param odoo_new database.uuid "$(cat /proc/sys/kernel/random/uuid)" || return 1
    elif [ "$(get MODE)" = live ]; then
        sql "UPDATE ir_mail_server SET active = true WHERE id::text = ANY(string_to_array(
                 (SELECT value FROM ir_config_parameter WHERE key = 'i360.held_mail_servers'), ','));
             DELETE FROM ir_config_parameter WHERE key = 'i360.held_mail_servers'" odoo_new || return 1
    else
        mail_hold odoo_new || return 1
    fi
    param odoo_new web.base.url "https://$DOMAIN" && param odoo_new web.base.url.freeze True &&
        param odoo_new report.url http://localhost:8069 && param odoo_new i360.ready 1
}

restore() {  # restore FILE [nobackup]; the current data is replaced only after the new copy is complete
    local file="$1" work names
    [ -f "$file" ] || die "file not found: $file"
    names="$(unzip -Z1 "$file")" || die "not a zip file"
    grep -qx dump.sql <<<"$names" && grep -q '^filestore/' <<<"$names" ||
        die "the zip must hold dump.sql and filestore/. On Odoo.sh choose 'with filestore'."
    db_up; build
    if [ "${2:-}" != nobackup ] && exists odoo; then backup restore; fi
    work="$(mktemp -d "$ROOT/.unpack.XXXXXX")"
    unzip -q "$file" -d "$work"
    chmod -R a+rX "$work"
    say "Restoring ${file##*/}"
    drop odoo_new
    db createdb -U odoo -T template0 -E UTF8 --lc-collate=C odoo_new </dev/null
    if ! prepare_db "$work"; then
        drop odoo_new; rm -rf "${work:?}"
        die "restore failed; the current data was not touched"
    fi
    dc stop odoo >/dev/null 2>&1 || true
    tool --user root --entrypoint bash -v "$work/filestore:/restore:ro" tool -c '
        set -e
        mkdir -p /var/lib/odoo/filestore; cd /var/lib/odoo/filestore
        rm -rf ./odoo_new ./odoo_old
        cp -r /restore ./odoo_new
        chown -R odoo:odoo /var/lib/odoo/filestore
        if [ -d ./odoo ]; then mv ./odoo ./odoo_old; fi
        mv ./odoo_new ./odoo
        rm -rf ./odoo_old' </dev/null
    drop odoo
    sql 'ALTER DATABASE odoo_new RENAME TO odoo' postgres
    rm -rf "${work:?}"
    dc up -d odoo >/dev/null 2>&1
    healthy || die "restored, but Odoo is not answering. See: i360 $ENVN logs"
    say "Done: https://$DOMAIN"
}

empty() {  # a new test database with the apps that production has
    local apps pass
    pass="$(get ADMIN_PASSWORD)"
    [ "${#pass}" -ge 12 ] || die "ADMIN_PASSWORD in $DIR/.env must have 12 characters or more"
    apps="$(cd "$ROOT/prod" && docker compose --env-file .env exec -T db psql -U odoo -d odoo -qAtc \
        "SELECT string_agg(name, ',') FROM ir_module_module WHERE state = 'installed'" </dev/null)" || die "production has no database yet"
    db_up; build
    if exists odoo; then backup restore; fi
    dc stop odoo >/dev/null 2>&1 || true
    drop odoo_new
    tool --entrypoint bash tool -c 'rm -rf /var/lib/odoo/filestore/odoo_new' </dev/null
    say "Creating an empty database with the apps of production. This takes several minutes."
    if ! { tool tool odoo -d odoo_new -i base --workers=0 --max-cron-threads=0 --no-http --stop-after-init </dev/null &&
           sql "UPDATE res_partner SET country_id = (SELECT id FROM res_country WHERE code = 'SA')
                WHERE id = (SELECT partner_id FROM res_company ORDER BY id LIMIT 1)" odoo_new &&
           tool tool odoo -d odoo_new -i "$apps" --workers=0 --max-cron-threads=0 --no-http --stop-after-init </dev/null &&
           tool tool odoo neutralize -d odoo_new </dev/null &&
           tool -e ADMIN_PASSWORD="$pass" tool odoo shell -d odoo_new --no-http --max-cron-threads=0 <<'PY' | grep -qx PASSWORD_SET
import os
env.ref('base.user_admin').password = os.environ['ADMIN_PASSWORD']
env.cr.commit()
print('PASSWORD_SET')
PY
         }; then
        drop odoo_new; dc up -d odoo >/dev/null 2>&1
        die "could not create it; the previous test data was not touched"
    fi
    param odoo_new web.base.url "https://$DOMAIN"; param odoo_new web.base.url.freeze True
    param odoo_new report.url http://localhost:8069; param odoo_new i360.ready 1
    tool --entrypoint bash tool -c 'cd /var/lib/odoo/filestore; mkdir -p ./odoo_new; rm -rf ./odoo; mv ./odoo_new ./odoo' </dev/null
    drop odoo
    sql 'ALTER DATABASE odoo_new RENAME TO odoo' postgres
    dc up -d odoo >/dev/null 2>&1
    healthy || die "created, but Odoo is not answering. See: i360 $ENVN logs"
    say "Done: https://$DOMAIN   user: admin   password: ADMIN_PASSWORD in $DIR/.env"
}

changed_modules() {  # installed modules whose files differ between two commits
    local m out=""
    for m in $(git diff --name-only "$1" "$2" -- addons | cut -d/ -f2 | sort -u); do
        [[ "$m" =~ ^[a-z0-9_]+$ ]] || continue
        git cat-file -e "$2:addons/$m/__manifest__.py" 2>/dev/null || continue
        if [ "$(sql "SELECT 1 FROM ir_module_module WHERE name='$m' AND state IN ('installed','to upgrade')")" = 1 ]; then
            out="$out,$m"
        fi
    done
    echo "${out#,}"
}

update_modules() { tool tool odoo -d odoo -u "$1" --workers=0 --max-cron-threads=0 --no-http --stop-after-init </dev/null; }

deploy() {  # deploy [quiet]
    local old new mods before ok=1
    git fetch -q origin "$BRANCH" || die "cannot read $BRANCH from GitHub"
    old="$(git rev-parse HEAD)"; new="$(git rev-parse FETCH_HEAD)"
    if [ "$old" = "$new" ]; then [ "${1:-}" = quiet ] || say "Already on the newest commit"; return 0; fi
    # a commit that failed is not tried again by itself
    if [ -f "$FAILED" ] && [ "$(cat "$FAILED")" = "$new" ]; then
        [ "${1:-}" != quiet ] || return 0
    fi
    say "Deploying $BRANCH: $(git log -1 --format='%h %s' "$new")"
    db_up
    if ! exists odoo; then git reset -q --hard "$new"; say "No database yet; code updated"; return 0; fi
    mods="$(changed_modules "$old" "$new")"
    [ -z "$mods" ] || dc stop odoo >/dev/null 2>&1   # nobody works between the backup and the update
    backup deploy; before="$LAST"
    git reset -q --hard "$new"
    dc build -q odoo >/dev/null || ok=0
    if [ $ok = 1 ] && [ -n "$mods" ]; then say "Updating: $mods"; update_modules "$mods" || ok=0; fi
    if [ $ok = 1 ]; then dc up -d --force-recreate odoo >/dev/null 2>&1 && healthy || ok=0; fi
    if [ $ok = 1 ]; then rm -f "${FAILED:?}"; prune; say "Deployed: https://$DOMAIN"; return 0; fi
    echo "$new" > "$FAILED"
    say "FAILED. Returning to $(git log -1 --format='%h %s' "$old") and the data from before the deploy"
    git reset -q --hard "$old"; build
    if [ -n "$mods" ]; then restore "$before" nobackup
    else dc up -d --force-recreate odoo >/dev/null 2>&1; healthy || die "Odoo is not answering"; fi
    exit 1
}

case "$CMD" in
status)
    dc ps; echo
    echo "Branch:  $BRANCH @ $(git log -1 --format='%h %s (%cr)')"
    [ ! -f "$FAILED" ] || echo "FAILED deploy: $(cat "$FAILED")"
    echo "Address: https://$DOMAIN"; echo "Mode:    $(get MODE)"
    echo "Backups: $BACKUPS"; ls -1sh "$BACKUPS" 2>/dev/null | tail -8 ;;
logs) dc logs -f --tail=200 odoo ;;
shell) dc exec odoo bash -c 'PGHOST=$HOST PGUSER=$USER PGPASSWORD=$PASSWORD exec odoo shell -d odoo --no-http --max-cron-threads=0' ;;
psql) dc exec db psql -U odoo -d odoo ;;
restart) lock; dc restart odoo ;;
backup)
    case "${ARG:=manual}" in manual|daily) ;; *) usage ;; esac
    lock; db_up; exists odoo || { say "No database yet"; exit 0; }; backup "$ARG"; prune ;;
restore) [ -n "$ARG" ] || usage; ARG="$(realpath "$ARG")"; lock; restore "$ARG"; prune ;;
deploy) if [ "$ARG" = quiet ]; then lock nowait; else lock; fi; deploy "$ARG" ;;
update)
    [[ "$ARG" =~ ^[a-z0-9_,]+$ ]] || usage
    lock; db_up; dc stop odoo >/dev/null 2>&1; backup deploy; ok=1
    update_modules "$ARG" || ok=0
    if [ $ok = 0 ]; then restore "$LAST" nobackup; die "the update failed; the data from before it is back"; fi
    dc up -d odoo >/dev/null 2>&1; healthy || die "Odoo is not answering"; say "Updated: $ARG" ;;
empty)
    [ "$ENVN" = test ] || die "empty only works on test"
    lock; empty; prune ;;
refresh)
    [ "$ENVN" = test ] || die "refresh only replaces test"
    lock; out="$("$0" prod backup)"; echo "$out"
    restore "$(sed -n 's/.*Backup: //p' <<<"$out")"; prune ;;
live|hold)
    [ "$ENVN" = prod ] || die "test stays neutralized; only prod has this switch"
    lock; db_up
    if [ "$CMD" = live ]; then mail_release; else mail_hold odoo; fi
    sed -i "s/^MODE=.*/MODE=$CMD/" .env
    dc up -d odoo >/dev/null 2>&1; healthy || die "Odoo is not answering"; say "Production is now: $CMD" ;;
*) usage ;;
esac
