"""Der Dienst `oaap` im Paket forgejo -- der Ablagen-Konnektor (RFC-0121 §3.5, §10.2).

Er tut drei Dinge und sonst nichts:

1. **MCP-Tür** `/oaap/mcp` (oaap.work.stores/1): das MCP-Gateway des Mandanten
   ruft sie als die Person; jeder Aufruf an Forgejo trägt `Sudo` (stores.py).
2. **Schlüssel**: Mit dem Konto `oaap-konnektor` (ein technischer
   Administrator, den der Einstiegsschritt des Dienstes web anlegt) holt er
   sich beim Start einen Schlüssel mit genau diesen Rechten -- `write:repository`,
   `write:user`, `read:admin` (Z2), seit +oaap.3 `write:admin` für den Admin-Weg
   der Organisationen (RFC-0131 D4), seit +oaap.4 `read:organization`, um eine
   Organisation und ihre Owner zu lesen (gemessen 05.12.: ohne es 403) -- und
   hält ihn nur im Speicher. Alte
   Schlüssel dieses Kontos löscht er dabei.
3. **Einrichtungstür** `/oaap/setup` (RFC-0104, RFC-0131): Organisationen für
   Unternehmen und Teams des Mandanten, nur mit dem Einrichtungsschlüssel der
   Plattform (setup_door.py).

Ohne `OAAP_FORGEJO_CONNECTOR_SECRET` bleibt der Konnektor aus; Forgejo läuft
wie immer. Zustand unter `/oaap/healthz` (nie ein Geheimnis).
"""
import base64
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import mcpdoor
import setup_door
import stores

ENV = os.environ
PORT = int(ENV.get("PORT") or "8000")
VERSION = "0.2.0"
ACCOUNT = "oaap-konnektor"
# +oaap.5 (RFC-0146 §13, F13 gemessen 08.12.2026): POST /orgs/{o}/repos verlangt
# write:organization.
SCOPES = ["write:repository", "write:user", "read:admin", "write:admin", "read:organization",
          "write:organization"]
TOKEN_PREFIX = "oaap-konnektor-"


def log(msg):
    print(f"oaap-forgejo: {msg}", flush=True)


class Forgejo:
    """Forgejos API mit dem Schlüssel des technischen Kontos. `request` mit `sudo`
    für alles, was Inhalte betrifft; ohne nur für Nachschlagen und Version."""

    def __init__(self, env):
        self.base = (env.get("OAAP_FORGEJO_INTERNAL_URL") or "http://web:3000").rstrip("/")
        self.secret = env.get("OAAP_FORGEJO_CONNECTOR_SECRET") or ""
        self.token = None
        self.lock = threading.Lock()
        self._version = None

    def _raw(self, method, path, body=None, headers=None, timeout=30):
        data = json.dumps(body).encode() if body is not None else None
        h = {"Accept": "application/json", **(headers or {})}
        if data is not None:
            h["Content-Type"] = "application/json"
        req = urllib.request.Request(self.base + "/api/v1" + path, data=data, headers=h, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read()
                return r.status, (json.loads(raw) if raw else None), dict(r.headers)
        except urllib.error.HTTPError as e:
            raw = e.read()
            try:
                doc = json.loads(raw) if raw else None
            except ValueError:
                doc = None
            return e.code, doc, dict(e.headers or {})

    def healthy(self):
        try:
            with urllib.request.urlopen(self.base + "/api/healthz", timeout=10) as r:
                return r.status == 200
        except (urllib.error.URLError, OSError):
            return False

    def _basic(self):
        pair = f"{ACCOUNT}:{self.secret}".encode()
        return {"Authorization": "Basic " + base64.b64encode(pair).decode()}

    def mint(self):
        """Alte Schlüssel des Kontos weg, ein neuer mit SCOPES. Wirft RuntimeError."""
        st, toks, _ = self._raw("GET", f"/users/{ACCOUNT}/tokens?limit=50", headers=self._basic())
        if st == 401:
            raise RuntimeError("das Konto oaap-konnektor meldet sich nicht an (noch nicht angelegt "
                               "oder anderes Geheimnis)")
        if st != 200:
            raise RuntimeError(f"Schlüssel lesen ging nicht ({st})")
        for t in toks or []:
            if str(t.get("name", "")).startswith(TOKEN_PREFIX):
                self._raw("DELETE", f"/users/{ACCOUNT}/tokens/{t['id']}", headers=self._basic())
        name = TOKEN_PREFIX + time.strftime("%Y%m%dT%H%M%S")
        st, doc, _ = self._raw("POST", f"/users/{ACCOUNT}/tokens", {"name": name, "scopes": SCOPES},
                               headers=self._basic())
        if st != 201 or not (doc or {}).get("sha1"):
            raise RuntimeError(f"Schlüssel anlegen ging nicht ({st})")
        with self.lock:
            self.token = doc["sha1"]
        st, me, _ = self.request("GET", "/user")
        if st != 200 or not me.get("is_admin"):
            raise RuntimeError("oaap-konnektor ist kein Administrator -- Sudo ginge nicht")
        return name

    def request(self, method, path, body=None, sudo=None):
        with self.lock:
            tok = self.token
        if not tok:
            return 503, {"message": "kein Schlüssel"}, {}
        h = {"Authorization": "token " + tok}
        if sudo:
            h["Sudo"] = sudo
        st, doc, hdr = self._raw(method, path, body, h)
        if st == 401:                       # Schlüssel weg (Datenbank zurückgespielt?): einmal neu
            try:
                self.mint()
            except RuntimeError as e:
                log(f"new key failed: {e}")
                return st, doc, hdr
            with self.lock:
                h["Authorization"] = "token " + self.token
            st, doc, hdr = self._raw(method, path, body, h)
        return st, doc, hdr

    def version(self):
        if self._version is None:
            st, doc, _ = self.request("GET", "/version")
            self._version = (doc or {}).get("version") if st == 200 else None
        return self._version


fj = Forgejo(ENV)


def _identity_with_idp(headers, _base=mcpdoor.identity):
    who = _base(headers)
    who["idp"] = (headers.get("X-OAAP-User-Idp") or "").strip()
    return who


mcpdoor.identity = _identity_with_idp
door = mcpdoor.Door("oaap-forgejo-stores", VERSION,
                    "Die Repositories in Forgejo als Ablagen (oaap.work.stores/1), als die Person.")
connector = stores.Connector(fj, ENV)
stores.register(door, connector)
STATE = {"phase": "waiting", "since": None, "notes": [], "forgejo": None}


def note(msg):
    log(msg)
    STATE["notes"] = (STATE["notes"] + [msg])[-20:]


def startup():
    if not fj.secret:
        STATE["phase"] = "off"
        note("OAAP_FORGEJO_CONNECTOR_SECRET is empty -- the connector stays off")
        return
    for attempt in range(1, 100000):
        try:
            # /api/healthz, nicht /api/v1/version: mit REQUIRE_SIGNIN_VIEW
            # antwortet die API ohne Anmeldung 403 (gemessen 24.11.).
            if not fj.healthy():
                raise RuntimeError("Forgejo antwortet noch nicht")
            name = fj.mint()
            STATE["forgejo"] = fj.version()
            STATE["phase"] = "ready"
            STATE["since"] = time.strftime("%Y-%m-%dT%H:%M:%S")
            log(f"ready: Forgejo {STATE['forgejo']}, key {name} ({', '.join(SCOPES)})")
            return
        except (RuntimeError, OSError) as e:
            if attempt == 1 or attempt % 10 == 0:
                note(f"start, attempt {attempt}: {e}")
        time.sleep(min(30, 3 * attempt))


class Handler(BaseHTTPRequestHandler):
    server_version = "oaap-forgejo"

    def log_message(self, fmt, *args):
        sys.stdout.write("%s %s\n" % (self.address_string(), fmt % args))

    def _send(self, code, doc):
        raw = json.dumps(doc, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def _path(self):
        return urllib.parse.urlsplit(self.path).path.rstrip("/") or "/"

    def _setup_gate(self):
        """None, wenn die Einrichtungstür antworten darf; sonst schon gesendet."""
        if not setup_door.authorized(self.headers, ENV):
            self._send(403, {"v": 1, "error": "nur mit dem Einrichtungsschlüssel"})
            return False
        if STATE["phase"] != "ready":
            self._send(503, {"v": 1, "error": f"der Dienst ist noch nicht bereit ({STATE['phase']})"})
            return False
        return True

    def do_GET(self):
        path = self._path()
        if path == "/oaap/mcp":
            return door.serve(self)
        if path == "/oaap/setup":
            if not self._setup_gate():
                return None
            q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            try:
                code, doc = setup_door.get(fj, (q.get("kind") or [""])[0], (q.get("id") or [""])[0])
            except setup_door.Unavailable as e:
                code, doc = 503, {"v": 1, "error": str(e)}
            return self._send(code, doc)
        if path in ("/oaap/healthz", "/oaap/status"):
            return self._send(200, {"ok": True, "phase": STATE["phase"], "since": STATE["since"],
                                    "forgejo": STATE["forgejo"], "notes": STATE["notes"][-5:],
                                    "scopes": SCOPES})
        return self._send(404, {"error": "nicht hier"})

    def do_POST(self):
        if self._path() == "/oaap/setup":
            if not self._setup_gate():
                return None
            n = int(self.headers.get("Content-Length") or 0)
            if n > 256 * 1024:
                return self._send(400, {"v": 1, "error": "zu groß"})
            body = self.rfile.read(n)
            actor = setup_door.actor_of(self.headers)
            try:
                code, doc = setup_door.post(fj, body, actor)
            except setup_door.Malformed as e:
                code, doc = 400, {"v": 1, "error": str(e)}
            log(f"setup by {actor}: {json.dumps(doc, ensure_ascii=False)[:500]}")
            return self._send(code, doc)
        if self._path() != "/oaap/mcp":
            return self._send(404, {"error": "nicht hier"})
        if STATE["phase"] == "off":
            return self._send(503, {"error": "Der Ablagen-Konnektor ist aus: "
                                             "OAAP_FORGEJO_CONNECTOR_SECRET fehlt."})
        if STATE["phase"] != "ready":
            return self._send(503, {"error": f"der Dienst ist noch nicht bereit ({STATE['phase']})"})
        return door.serve(self)


def main():
    threading.Thread(target=startup, daemon=True).start()
    srv = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    log(f"listening on {PORT}")
    srv.serve_forever()


if __name__ == "__main__":
    main()
