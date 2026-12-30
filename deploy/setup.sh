#!/bin/bash
# Prepares the VPS (Ubuntu/Debian with Docker and Traefik already running). Safe to run again: it keeps
# existing passwords and data, and it does not touch other projects.
#   bash setup.sh PROD_DOMAIN TEST_DOMAIN [COMMUNITY_DOMAIN]
set -euo pipefail
ROOT="${I360_ROOT:-/opt/industry360}"
REPO="${I360_REPO:-https://github.com/ahmedalghammouri/Industry360_Odoo20.git}"
PROD="${1:?production domain}"; TEST="${2:?test domain}"; COMMUNITY="${3:-}"
[ "$PROD" != "$TEST" ] && [ "$COMMUNITY" != "$PROD" ] && [ "$COMMUNITY" != "$TEST" ] || { echo "The domains must differ" >&2; exit 1; }
for c in docker git zip unzip openssl flock; do
    command -v "$c" >/dev/null || { echo "Missing: $c   (apt install -y git zip unzip openssl util-linux)" >&2; exit 1; }
done

mkdir -p "$ROOT/enterprise" "$ROOT/no-enterprise" "$ROOT/backups"; chmod 700 "$ROOT/backups"
env_for() {  # NAME BRANCH DOMAIN MODE [ENTERPRISE_FOLDER]
    local d="$ROOT/$1"
    [ -d "$d/.git" ] || git clone -q --branch "$2" "$REPO" "$d"
    [ -f "$d/.env" ] || (umask 077; cat > "$d/.env" <<EOF
ENV_NAME=$1
BRANCH=$2
APP_DOMAIN=$3
POSTGRES_PASSWORD=$(openssl rand -hex 24)
ADMIN_PASSWORD=$(openssl rand -hex 10)
ENTERPRISE_DIR=$ROOT/${5:-enterprise}
BACKUP_DIR=$ROOT/backups/$1
MODE=$4
ODOO_WORKERS=2
ODOO_MEM_LIMIT=3g
EOF
    )
    sed -i "s/^APP_DOMAIN=.*/APP_DOMAIN=$3/" "$d/.env"
    echo "$1: $d (branch $2, https://$3)"
}
env_for prod main "$PROD" hold
env_for test staging "$TEST" live
# Odoo Community: the Enterprise folder it sees is empty
[ -z "$COMMUNITY" ] || env_for community main "$COMMUNITY" live no-enterprise

# a copy, because a deploy replaces the file in the checkout while it runs
install -m 755 "$ROOT/prod/deploy/i360.sh" /usr/local/bin/i360
if [ -d /run/systemd/system ]; then
    install -m 644 "$ROOT"/prod/deploy/systemd/i360-* /etc/systemd/system/
    systemctl daemon-reload
    systemctl enable --now i360-deploy@prod.timer i360-deploy@test.timer i360-backup@prod.timer i360-backup@test.timer
    [ -z "$COMMUNITY" ] || systemctl enable --now i360-deploy@community.timer i360-backup@community.timer
fi
[ -f "$ROOT/enterprise/web_enterprise/__manifest__.py" ] || echo "Next: copy Odoo Enterprise 20 into $ROOT/enterprise"
