# Container-Registry (OAAP-Verpackung)

Eine eigene Docker-/OCI-Registry auf der Plattform, auf Basis des
offiziellen `registry`-Images (CNCF Distribution, Version 3). Gedacht für
eigene Images, die nicht in eine fremde Registry sollen — etwa als
Ablage beim Umzug eines alten Servers oder als Quelle für Images, die
eine andere OAAP-Instanz zieht.

## Was das Paket tut

- Registry-API unter `/v2/`, Daten im Storage-Mount `/var/lib/registry`.
- **Anmeldung per Benutzer/Passwort** aus der OAAP-Konfiguration
  (`REGISTRY_USER`, `REGISTRY_PASSWORD`). Ohne Passwort bleibt die
  Registry gesperrt (HTTP 503) und steht im Portal auf „ungesund" —
  so steht nie eine offene Registry auf der öffentlichen Route.
- `/health` für die Gesundheitsseite des Portals.
- Löschen von Images ist erlaubt (`skopeo delete`, Aufräumen).
- Keine Oberfläche: Bedienung über `docker`, `podman` oder `skopeo`.

Technisch sitzt im Container ein kleiner Caddy vor der Registry, der die
Anmeldung übernimmt — das nackte Image bringt seit 2.7 kein `htpasswd`
mehr mit und würde mit aktiver Anmeldung auch auf `/health` mit 401
antworten. Die Registry selbst lauscht nur auf `127.0.0.1:5010`.

## Installation

Portal → Store → „Container-Registry" → Installieren, danach auf der
Objektseite der Instanz das **Passwort** setzen (Pflichtfeld; der
Container wird dabei neu erzeugt). Oder per CLI:

```sh
sudo oaap app install https://github.com/MDJoerg/oaap-store --path apps/registry
sudo oaap app config set registry REGISTRY_PASSWORD '<passwort>'
```

Mehrere Registries auf einem Knoten: `--name registry-kunden` usw.

## Adresse für Docker-Clients

Docker kennt keine Pfad-Präfixe — die Registry braucht einen **eigenen
Hostnamen** (RFC-0005 Stufe 3 / RFC-0018), z. B. `registry.example.org`,
der auf die Plattform zeigt. Das Gateway liefert TLS (Let's Encrypt),
dann genügt:

```sh
docker login registry.example.org            # Benutzer/Passwort aus der Konfiguration
docker tag mein-image:1.0 registry.example.org/mein-image:1.0
docker push registry.example.org/mein-image:1.0
```

Im LAN ohne Hostnamen (HTTP über den Gateway-Port aus `sudo oaap app
list`) verlangt Docker einen Eintrag `insecure-registries` in der
`daemon.json` — für Tests brauchbar, für den Dauerbetrieb den Hostnamen
nehmen.

Images von einer anderen Registry direkt hierher kopieren, ohne lokalen
Docker:

```sh
skopeo copy --dest-creds oaap:<passwort> \
  docker://alte-registry.example.org/app:latest \
  docker://registry.example.org/app:latest
```

## Hinweise

- Die öffentliche Route wird vom Gateway gedrosselt (RFC-0010, Standard
  300 Anfragen/Minute je Client). Ein Push mit sehr vielen Layern kann
  daran stoßen — dann `sudo oaap app throttle set registry 1000/60`.
- Das Passwort liegt als `secret` in der Instanz-Konfiguration und damit
  im Plattform-Backup. Für Dienstleister-Zugriff später eigene Konten
  (Paket-Ausbaustufe: mehrere Benutzer, Lese-/Schreibrechte je Repo).
- Speicherplatz: Die Registry räumt nicht von selbst auf. Gelöschte Tags
  geben Platz erst nach einer Garbage Collection frei:
  `sudo docker exec oaap-app-registry registry garbage-collect /etc/distribution/config.yml`
