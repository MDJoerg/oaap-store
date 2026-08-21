#!/bin/sh
# OAAP-Startskript: Caddy (Anmeldung + /health) vor der Registry.
# Konfiguration kommt aus der OAAP-Instanz-Umgebung:
#   REGISTRY_USER      Benutzername fuer docker login (Default: oaap)
#   REGISTRY_PASSWORD  Passwort (secret) — ohne Passwort bleibt die
#                      Registry gesperrt und meldet sich "ungesund".
#   OAAP_APP_SECRET    von der Plattform; dient als stabiles
#                      REGISTRY_HTTP_SECRET (Upload-Sitzungen ueberleben
#                      damit einen Neustart).
set -eu

USER_NAME="${REGISTRY_USER:-oaap}"
PASSWORD="${REGISTRY_PASSWORD:-}"

if [ -z "${REGISTRY_HTTP_SECRET:-}" ]; then
    if [ -n "${OAAP_APP_SECRET:-}" ]; then
        REGISTRY_HTTP_SECRET="$OAAP_APP_SECRET"
    else
        REGISTRY_HTTP_SECRET="$(head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n')"
    fi
    export REGISTRY_HTTP_SECRET
fi

# Caddy braucht ein beschreibbares Verzeichnis (kein Storage-Mount noetig)
export XDG_DATA_HOME=/tmp/caddy XDG_CONFIG_HOME=/tmp/caddy
mkdir -p /tmp/caddy
CADDYFILE=/tmp/caddy/Caddyfile

# Caddyfile zeilenweise schreiben — der bcrypt-Hash enthaelt '$' und
# darf nicht durch eine Shell-Expansion laufen.
{
    printf '%s\n' '{' '	admin off' '	auto_https off' '}' ':5000 {'
    printf '%s\n' '	handle /health {'
    if [ -n "$PASSWORD" ]; then
        printf '%s\n' '		respond "ok" 200'
    else
        printf '%s\n' '		respond "Registry gesperrt: Passwort in der OAAP-Konfiguration setzen" 503'
    fi
    printf '%s\n' '	}' '	handle {'
    if [ -n "$PASSWORD" ]; then
        HASH="$(caddy hash-password --plaintext "$PASSWORD")"
        printf '%s\n' '		basic_auth {'
        printf '\t\t\t%s %s\n' "$USER_NAME" "$HASH"
        printf '%s\n' '		}'
        printf '%s\n' '		reverse_proxy 127.0.0.1:5010'
    else
        printf '%s\n' '		respond "Registry gesperrt: Passwort in der OAAP-Konfiguration setzen" 503'
    fi
    printf '%s\n' '	}' '}'
} > "$CADDYFILE"

if [ -z "$PASSWORD" ]; then
    echo "oaap-registry: REGISTRY_PASSWORD ist leer — Registry bleibt gesperrt, bis ein Passwort gesetzt ist." >&2
fi

# Registry-Konfiguration des Basis-Images finden (Pfad unterscheidet
# sich zwischen registry:2 und registry:3)
CONFIG=""
for c in /etc/distribution/config.yml /etc/docker/registry/config.yml; do
    if [ -f "$c" ]; then CONFIG="$c"; break; fi
done
if [ -z "$CONFIG" ]; then
    echo "oaap-registry: keine Registry-Konfiguration gefunden" >&2
    exit 1
fi

# Registry im Hintergrund, Caddy im Vordergrund (PID 1 bleibt das Skript:
# stirbt die Registry, beendet der Trap auch Caddy -> Container startet neu)
registry serve "$CONFIG" &
REG_PID=$!
caddy run --config "$CADDYFILE" --adapter caddyfile &
CADDY_PID=$!

trap 'kill $REG_PID $CADDY_PID 2>/dev/null; exit 0' TERM INT

# Warten, bis einer der beiden Prozesse endet; dann den anderen beenden
while kill -0 "$REG_PID" 2>/dev/null && kill -0 "$CADDY_PID" 2>/dev/null; do
    sleep 2
done
kill $REG_PID $CADDY_PID 2>/dev/null || true
exit 1
