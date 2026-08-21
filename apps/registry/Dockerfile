# OAAP-Verpackung der CNCF Distribution Registry (das "registry"-Image).
#
# Das nackte Registry-Image hat zwei Eigenschaften, die auf einer OAAP-
# Plattform stören: (1) mit eingeschalteter Anmeldung antwortet es auf
# JEDEM Pfad mit 401 — die Gesundheitsprüfung des Portals erwartet aber
# HTTP 200; (2) ab Version 2.7 bringt es kein htpasswd-Werkzeug mehr mit,
# der Betreiber müsste die Passwortdatei anderswo erzeugen.
#
# Deshalb sitzt ein kleiner Caddy vor der Registry (nur IM Container):
#   - /health  -> 200 (oder 503, solange kein Passwort gesetzt ist)
#   - alles andere -> Basic Auth mit Benutzer/Passwort aus der
#     OAAP-Konfiguration, dann weiter an die Registry auf 127.0.0.1:5010
# Die Registry selbst läuft ohne eigene Anmeldung und ist nur über den
# Caddy erreichbar (Port 5010 wird nicht veröffentlicht).

FROM caddy:2 AS caddy

FROM registry:3
COPY --from=caddy /usr/bin/caddy /usr/local/bin/caddy
COPY entrypoint.sh /usr/local/bin/oaap-entrypoint.sh
RUN chmod +x /usr/local/bin/oaap-entrypoint.sh

# Registry nur lokal lauschen lassen (5010 — das Image legt seinen
# Debug-Listener standardmaessig auf :5001, den schalten wir ab); hinter dem Gateway relative
# Upload-URLs (sonst stünde der Container-Hostname in Location-Headern);
# Löschen von Images erlauben (skopeo delete / Aufräumen).
ENV REGISTRY_HTTP_ADDR=127.0.0.1:5010 \
    REGISTRY_HTTP_DEBUG_ADDR="" \
    REGISTRY_HTTP_RELATIVEURLS=true \
    REGISTRY_STORAGE_DELETE_ENABLED=true

EXPOSE 5000
ENTRYPOINT ["/usr/local/bin/oaap-entrypoint.sh"]
