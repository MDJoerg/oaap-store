#!/bin/sh
# Legt das technische Konto „oaap-konnektor" an oder zieht sein Kennwort
# nach (RFC-0121 §10.2). Der Dienst oaap holt sich damit einen Schlüssel und
# handelt mit Sudo immer als die Person -- nie in eigenem Namen an Inhalten.
# Läuft im Hintergrund bei jedem Start, sobald Forgejo antwortet, und endet.
#
# Nebenwirkung, gewollt: Forgejo hat damit einen Administrator, die
# Anmeldequelle „oaap" wartet nicht mehr auf einen von Hand angelegten
# (oidc-source.sh) -- und die erste Person über den Realm wird KEIN
# Administrator.
#
# Das Kennwort steht für die Dauer EINES Aufrufs in der Prozessliste des
# Containers: Forgejos Kommandozeile nimmt es nur als Option.
set -u

log() { echo "oaap-connector-account: $*"; }

i=0
until wget -q -O /dev/null http://127.0.0.1:3000/api/healthz; do
    i=$((i + 1))
    if [ "$i" -ge 180 ]; then
        log "Forgejo answered nothing within 6 minutes -- account not set"
        exit 1
    fi
    sleep 2
done

fju() { su-exec git env GITEA_CUSTOM=/data/gitea forgejo admin user "$@"; }
name=oaap-konnektor

if fju list 2>/dev/null | awk 'NR > 1 { print $2 }' | grep -qx "$name"; then
    if fju change-password --username "$name" --password "$OAAP_FORGEJO_CONNECTOR_SECRET" \
            --must-change-password=false >/dev/null 2>&1; then
        log "account '$name' brought up to date"
    else
        log "updating account '$name' failed"
        exit 1
    fi
else
    if fju create --admin --username "$name" --email "$name@localhost.invalid" \
            --password "$OAAP_FORGEJO_CONNECTOR_SECRET" --must-change-password=false >/dev/null 2>&1; then
        log "account '$name' created (administrator, for the store connector only)"
    else
        log "creating account '$name' failed"
        exit 1
    fi
fi
