"""Der Ablagen-Konnektor für Forgejo (oaap.work.stores 0.1, RFC-0121 §3, §10.2).

Ein Konto oder eine Organisation ist ein Bereich, ein Repository eine Ablage,
ein Verzeichnis ein Ordner (beliebig tief), eine Datei ein Dokument. Jeder
Aufruf läuft **als die Person** (gemessen 24.11.2026, RFC-0121 §10.2):

1. Die Plattform nennt die Person mit `X-OAAP-User-Idp` ("<issuer> <sub>").
   Forgejo hat ihr Konto bei der ersten Anmeldung über den Realm angelegt und
   den `sub` als `login_name` behalten (Z1); der Dienst findet es mit
   `GET /admin/users?login_name=<sub>`. Ein anderer Aussteller als der des
   Mandanten zählt nicht.
2. Jeder Inhaltsaufruf trägt `Sudo: <login>` (Z2). Forgejo allein entscheidet,
   was die Person sieht und ändern darf (Z3).

Der Schlüssel dazu gehört einem technischen Administrator (`oaap-konnektor`).
Er handelt **nie** in eigenem Namen an Inhalten: `call()` ohne Person gibt es
nicht; ohne Sudo gehen nur das Nachschlagen des Kontos, die Version und (über
die Einrichtungstür, setup_door.py) das Anlegen einer Organisation für ihren
Owner auf dem Admin-Weg (RFC-0131).
Pfade sind `/ordner/…/datei.md`, wie sie im Repository stehen.
"""
import base64

import re
import threading
import time
import urllib.parse

KIND = "forgejo"
PROFILE = "oaap.work.stores/1"
ABOUT = {
    "kind": KIND,
    "profile": PROFILE,
    "levels": {"area": "Konto oder Organisation", "store": "Repository",
               "folder": "Ordner", "document": "Datei"},
    "revisions": True,          # Blob-sha; Forgejo verlangt sie und sagt 409 (Z4)
    "history": False,           # die Commits gibt es; das Verb kommt später
    "folders": "any",           # Ordner entstehen beim Schreiben (Z6)
    "move": True,               # ein Commit (ChangeFiles, from_path), auch ein Ordner bis MOVE_FILES
    "remove": "documents",      # nur Dateien; die Historie behält sie
    "create_store": True,       # Z8
    "create_area": True,        # RFC-0131: nur über die Einrichtungstür (Mandanten-Admin, D3)
    "area_word": "Organisation",
    "binary": "listed",         # Binärdateien stehen in der Liste, lesen nur Text
    "propose": False,           # Pull Requests später
    "sections": False,          # die Ablagetür des Gateways schneidet Abschnitte
    "may": "full",              # Forgejo nennt pull/push je Repository
    "identity": "assertion",
    "origin": "commit",         # Autor = Person, Vermerk als Trailer (Z5)
    "search": "paths+text",     # keine Volltextsuche in der API (Z7): Pfade + begrenzt Text
}
STORE = re.compile(r"^[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}$")
AREA = re.compile(r"^[A-Za-z0-9_.-]{1,100}$")
BAD = re.compile(r"[\x00-\x1f\x7f\\]")
MAX_TEXT = 512 * 1024
TEXT_EXT = (".md", ".markdown", ".txt", ".rst", ".adoc", ".org", ".csv", ".json", ".yaml", ".yml",
            ".toml", ".ini", ".py", ".js", ".ts", ".sh", ".html", ".css", ".xml", ".sql")
MD_EXT = (".md", ".markdown")
PAGE = 50
SCAN_FILES = 25               # so viele Dateien liest eine Suche höchstens nach Text
SCAN_BYTES = 64 * 1024
MOVE_FILES = 50               # so viele Dateien verschiebt ein Ordner-Verschieben höchstens
TRAILER = "Via: oaap.work.stores (MCP-Gateway der Plattform)"
LOGIN_TTL = 600


class Refused(Exception):
    """Ein Satz für die Person; geht als Ergebnis mit isError zurück."""


def split_path(path):
    """'/a/b.md' -> ['a', 'b.md']; '/' -> []. Keine '..', keine versteckten Namen."""
    p = str(path or "/").strip()
    if not p.startswith("/"):
        p = "/" + p
    parts = [x for x in p.split("/") if x != ""]
    for x in parts:
        if x in (".", "..") or x.startswith(".") or BAD.search(x) or len(x) > 255:
            raise Refused(f"Pfad {p}: „{x}“ geht hier nicht (kein .., keine versteckten Namen, "
                          "keine Steuerzeichen).")
    if len(parts) > 32:
        raise Refused(f"Pfad {p}: mehr als 32 Ebenen.")
    return parts


def check_store(store):
    s = str(store or "").strip()
    if not STORE.match(s):
        raise Refused(f"Ablage „{store}“: ein Repository heißt besitzer/name.")
    return s


def q(parts):
    return "/".join(urllib.parse.quote(x, safe="") for x in parts)


def slugify(name):
    s = str(name or "").strip().lower()
    for a, b in (("ä", "ae"), ("ö", "oe"), ("ü", "ue"), ("ß", "ss")):
        s = s.replace(a, b)
    s = re.sub(r"[^a-z0-9_.-]+", "-", s).strip("-.")
    return s[:100]


def is_text_name(name):
    n = name.lower()
    return n.endswith(TEXT_EXT) or "." not in n


class Connector:
    """Spricht Forgejo als eine Person. `fj` hat `request(method, path, body, sudo)` ->
    (status, doc, headers) und `version()`; die echte Fassung steht in app.py."""

    def __init__(self, fj, env):
        self.fj = fj
        self.issuer = (env.get("OAAP_OIDC_ISSUER") or "").rstrip("/")
        self.logins = {}          # sub -> (login, bis)
        self.lock = threading.Lock()

    # --- wer -------------------------------------------------------------------
    def login_of(self, who):
        idp = (who.get("idp") or "").strip()
        if not who.get("user") or not idp:
            raise Refused("Ohne Person kein Aufruf: die Plattform hat keine Anmeldung am Realm "
                          "genannt (X-OAAP-User-Idp fehlt).")
        iss, _, sub = idp.rpartition(" ")
        if not sub:
            raise Refused("Die Anmeldung der Person ist unvollständig (kein sub).")
        if self.issuer and iss.rstrip("/") != self.issuer:
            raise Refused("Die Person ist an einem anderen Realm angemeldet als Forgejo -- "
                          "ihr Konto hier ist nicht bekannt.")
        now = time.time()
        with self.lock:
            hit = self.logins.get(sub)
            if hit and hit[1] > now:
                return hit[0]
        st, doc, _ = self.fj.request("GET", "/admin/users?" + urllib.parse.urlencode(
            {"login_name": sub, "limit": 5}))
        if st != 200:
            raise Refused(f"Forgejo kann das Konto gerade nicht nachschlagen ({st}).")
        found = [u for u in doc or [] if u.get("login_name") == sub and u.get("source_id")]
        if not found:
            raise Refused("Du hast noch kein Konto in Forgejo. Melde dich einmal in Forgejo an "
                          "(über den Anmeldedienst), dann geht es auch hier.")
        if len(found) > 1:
            raise Refused("Zu deiner Anmeldung gibt es in Forgejo mehr als ein Konto -- die "
                          "Forgejo-Verwaltung muss das klären.")
        u = found[0]
        if u.get("prohibit_login") or u.get("active") is False:
            raise Refused("Dein Konto in Forgejo ist gesperrt.")
        with self.lock:
            self.logins[sub] = (u["login"], now + LOGIN_TTL)
        return u["login"]

    def call(self, who, method, path, body=None):
        """Ein Inhaltsaufruf, immer mit Sudo. Ohne Person wirft login_of."""
        login = self.login_of(who)
        st, doc, hdr = self.fj.request(method, path, body, sudo=login)
        return st, doc, hdr, login

    def get(self, who, path, what):
        st, doc, hdr, _ = self.call(who, "GET", path)
        if st in (403, 404):
            raise Refused(f"{what}: gibt es nicht oder ist für dich nicht sichtbar.")
        if st != 200:
            raise Refused(f"{what}: Forgejo antwortet {st}.")
        return doc, hdr

    def repo(self, who, store):
        s = check_store(store)
        doc, _ = self.get(who, f"/repos/{s}", f"Repository {s}")
        return doc

    def contents(self, who, store, parts):
        """-> (status, doc); doc ist eine Liste für einen Ordner, ein dict für eine Datei."""
        s = check_store(store)
        path = f"/repos/{s}/contents" + ("/" + q(parts) if parts else "")
        st, doc, _, _ = self.call(who, "GET", path)
        return st, doc

    # --- Verben ----------------------------------------------------------------
    def about(self, who):
        return {**ABOUT, "product": "Forgejo", "version": self.fj.version()}

    def areas(self, who):
        me, _ = self.get(who, "/user", "Dein Konto")
        orgs, _ = self.get(who, "/user/orgs?limit=50", "Organisationen")
        out = [{"id": me["login"], "title": me.get("full_name") or me["login"], "kind": "account"}]
        out += [{"id": o["username"], "title": o.get("full_name") or o["username"], "kind": "organisation"}
                for o in orgs or []]
        return {"areas": out}

    def stores(self, who, area=None, offset=0):
        offset = max(0, int(offset or 0))
        page, skip = offset // PAGE + 1, offset % PAGE
        if area:
            a = str(area).strip()
            if not AREA.match(a):
                raise Refused(f"Bereich „{area}“ ist kein Konto- oder Organisationsname.")
            me, _ = self.get(who, "/user", "Dein Konto")
            base = "/user/repos" if a == me["login"] else f"/orgs/{a}/repos"
        else:
            base = "/user/repos"
        doc, hdr = self.get(who, f"{base}?limit={PAGE}&page={page}", "Repositories")
        rows = (doc or [])[skip:]
        if area and base == "/user/repos":
            rows = [r for r in rows if (r.get("owner") or {}).get("login") == area]
        try:
            total = int((hdr or {}).get("X-Total-Count") or 0)
        except ValueError:
            total = 0
        total = max(total, offset + len(rows))
        nxt = (page * PAGE) if page * PAGE < total else None
        return {"stores": [{"id": r["full_name"], "title": r.get("name"),
                            "description": r.get("description") or "",
                            "private": bool(r.get("private")),
                            "may_write": bool((r.get("permissions") or {}).get("push"))} for r in rows],
                "offset": offset, "total": total, "next": nxt}

    def list(self, who, store, path="/"):
        parts = split_path(path)
        st, doc = self.contents(who, store, parts)
        if st in (403, 404):
            raise Refused(f"{path} gibt es in diesem Repository nicht (oder nicht für dich).")
        if st != 200:
            raise Refused(f"Forgejo antwortet {st}.")
        if isinstance(doc, dict):
            raise Refused(f"{path} ist eine Datei, kein Ordner.")
        items = []
        for e in doc or []:
            name = e.get("name") or ""
            if name.startswith("."):
                continue
            if e.get("type") == "dir":
                items.append({"name": name, "kind": "folder"})
            elif e.get("type") == "file":
                items.append({"name": name, "kind": "document", "size": e.get("size"),
                              "text": is_text_name(name)})
        return {"store": check_store(store), "path": "/" + "/".join(parts), "items": items}

    def _file(self, who, store, parts, path):
        if not parts:
            raise Refused("Das Repository selbst ist kein Dokument -- nenne eine Datei.")
        st, doc = self.contents(who, store, parts)
        if st in (403, 404):
            return None
        if st != 200:
            raise Refused(f"Forgejo antwortet {st}.")
        if isinstance(doc, list):
            raise Refused(f"{path} ist ein Ordner, keine Datei.")
        if doc.get("type") != "file":
            raise Refused(f"{path} ist keine gewöhnliche Datei ({doc.get('type')}).")
        return doc

    def read(self, who, store, path):
        parts = split_path(path)
        s = check_store(store)
        doc = self._file(who, s, parts, path)
        if doc is None:
            raise Refused(f"{path} gibt es nicht (oder nicht für dich).")
        if (doc.get("size") or 0) > MAX_TEXT:
            raise Refused(f"{path} ist größer als 512 KB.")
        try:
            text = base64.b64decode(doc.get("content") or "").decode("utf-8")
        except (ValueError, UnicodeDecodeError):
            raise Refused(f"{path} ist keine Textdatei.")
        name = parts[-1].lower()
        updated_by = None
        st, cs, _, _ = self.call(who, "GET", f"/repos/{s}/commits?" + urllib.parse.urlencode(
            {"path": "/".join(parts), "limit": 1, "stat": "false", "verification": "false",
             "files": "false"}))
        if st == 200 and cs:
            updated_by = ((cs[0].get("commit") or {}).get("author") or {}).get("name")
        return {"store": s, "path": "/" + "/".join(parts), "title": parts[-1],
                "revision": doc.get("sha"), "format": "markdown" if name.endswith(MD_EXT) else "text",
                "text": text, "updated_by": updated_by,
                "updated_at": doc.get("last_commit_when"), "commit": doc.get("last_commit_sha"),
                "url": doc.get("html_url") or ""}

    def write(self, who, store, path, text, revision=None, title=None):
        if not isinstance(text, str):
            raise Refused("text fehlt.")
        if len(text.encode("utf-8")) > MAX_TEXT:
            raise Refused("Der Text ist größer als 512 KB.")
        parts = split_path(path)
        s = check_store(store)
        cur = self._file(who, s, parts, path)
        rel = "/".join(parts)
        body = {"content": base64.b64encode(text.encode("utf-8")).decode("ascii")}
        if cur is not None:
            have = cur.get("sha")
            if revision in (None, ""):
                raise Refused(f"Die Datei gibt es schon (Revision {str(have)[:12]}): ein Schreiben nennt "
                              "die Revision, die es gelesen hat.")
            if str(revision) != have:
                raise Refused(f"Die Datei hat sich geändert: gelesen war Revision {str(revision)[:12]}, "
                              f"jetzt ist es {str(have)[:12]}. Erst neu lesen.")
            body["sha"] = have
            body["message"] = f"{title or rel} fortgeschrieben\n\n{TRAILER}"
            method = "PUT"
        else:
            if revision not in (None, "", "0", 0):
                raise Refused(f"{path} gibt es nicht mehr (gelesen war Revision {str(revision)[:12]}).")
            body["message"] = f"{title or rel} angelegt\n\n{TRAILER}"
            method = "POST"
        st, doc, _, _ = self.call(who, method, f"/repos/{s}/contents/{q(parts)}", body)
        if st == 409:
            raise Refused("Die Datei hat sich eben geändert. Erst neu lesen.")
        if st in (403, 404):
            raise Refused("Forgejo erlaubt dir das nicht (oder das Repository ist nicht sichtbar).")
        if st not in (200, 201):
            raise Refused(f"Schreiben ging nicht: Forgejo antwortet {st}.")
        return {"store": s, "path": "/" + rel, "revision": (doc.get("content") or {}).get("sha"),
                "created": method == "POST", "title": parts[-1],
                "commit": (doc.get("commit") or {}).get("sha")}

    def folder(self, who, store, path, title=None):
        """Git kennt keine leeren Ordner: der Ordner entsteht mit einer README.md."""
        parts = split_path(path)
        if not parts:
            raise Refused("Nenne den neuen Ordner: /ordner.")
        s = check_store(store)
        st, doc = self.contents(who, s, parts)
        if st == 200:
            raise Refused(f"{path} gibt es schon.")
        heading = str(title or parts[-1]).strip()[:200]
        self.write(who, s, "/" + "/".join(parts + ["README.md"]), f"# {heading}\n", None,
                         f"Ordner {'/'.join(parts)}")
        return {"store": s, "path": "/" + "/".join(parts), "title": heading,
                "note": "Git kennt keine leeren Ordner; er beginnt mit README.md."}

    def move(self, who, store, path, to, title=None):
        """Eine Datei oder einen Ordner verschieben/umbenennen -- in **einem** Commit
        (POST …/contents mit operation update + from_path). Das Ziel darf es nicht geben;
        ist es ein bestehender Ordner, landet die Quelle darin."""
        src, dst = split_path(path), split_path(to)
        if not src:
            raise Refused("Das Repository selbst verschiebt man nicht -- nenne eine Datei oder einen Ordner.")
        if not dst:
            dst = [src[-1]]
        s = check_store(store)
        st, doc = self.contents(who, s, src)
        if st in (403, 404):
            raise Refused(f"{path} gibt es nicht (oder nicht für dich).")
        if st != 200:
            raise Refused(f"Forgejo antwortet {st}.")
        is_dir = isinstance(doc, list)
        st2, doc2 = self.contents(who, s, dst)
        if st2 == 200 and isinstance(doc2, list):
            dst = dst + [src[-1]]                      # in den Ordner hinein
            st2, doc2 = self.contents(who, s, dst)
        if st2 == 200:
            raise Refused(f"/{'/'.join(dst)} gibt es schon -- Verschieben überschreibt nichts.")
        if dst[:len(src)] == src:
            raise Refused("Ein Ordner kann nicht in sich selbst verschoben werden.")
        if is_dir:
            base = "/".join(src)
            tree, truncated = self._tree(who, s)
            if truncated:
                raise Refused("Das Repository ist zu groß, um den Ordner sicher zu verschieben.")
            files = [e for e in tree if e.get("type") == "blob"
                     and (e.get("path") or "").startswith(base + "/")]
            if not files:
                raise Refused(f"{path} ist leer.")
            if len(files) > MOVE_FILES:
                raise Refused(f"{path} hat {len(files)} Dateien; hier werden höchstens {MOVE_FILES} "
                              "auf einmal verschoben.")
            pairs = [(e["path"], "/".join(dst) + e["path"][len(base):]) for e in files]
        else:
            if doc.get("type") != "file":
                raise Refused(f"{path} ist keine gewöhnliche Datei ({doc.get('type')}).")
            pairs = [("/".join(src), "/".join(dst))]
        ops = []
        for old, new in pairs:
            if any(x.startswith(".") for x in new.split("/")):
                raise Refused(f"/{new}: versteckte Namen gehen hier nicht.")
            cur = None if is_dir else doc
            if cur is None:
                sc, cur = self.contents(who, s, old.split("/"))
                if sc != 200 or not isinstance(cur, dict):
                    raise Refused(f"/{old} ist eben verschwunden. Erst neu ansehen.")
            # content mitgeben: ohne ihn wäre die Datei am neuen Ort leer
            ops.append({"operation": "update", "from_path": old, "path": new,
                        "sha": cur.get("sha"), "content": cur.get("content") or ""})
        what = title or f"{'/'.join(src)} → {'/'.join(dst)}"
        st, out, _, _ = self.call(who, "POST", f"/repos/{s}/contents",
                                  {"files": ops, "message": f"{what} verschoben\n\n{TRAILER}"})
        if st == 409:
            raise Refused("Etwas hat sich eben geändert. Erst neu ansehen.")
        if st in (403, 404):
            raise Refused("Forgejo erlaubt dir das nicht (oder das Repository ist nicht sichtbar).")
        if st == 422:
            raise Refused("Forgejo lehnt das Verschieben ab (Ziel gibt es schon oder der Pfad ist ungültig).")
        if st not in (200, 201):
            raise Refused(f"Verschieben ging nicht: Forgejo antwortet {st}.")
        return {"store": s, "from": "/" + "/".join(src), "path": "/" + "/".join(dst),
                "kind": "folder" if is_dir else "document", "files": len(ops),
                "commit": ((out or {}).get("commit") or {}).get("sha")}

    def remove(self, who, store, path, revision=None, title=None):
        """Eine Datei löschen, nur mit der gelesenen Revision. Ordner nicht;
        die Historie des Repositorys behält die Datei."""
        parts = split_path(path)
        s = check_store(store)
        if parts:
            st, doc = self.contents(who, s, parts)
        if not parts or (st == 200 and isinstance(doc, list)):
            raise Refused(f"{path or '/'} ist ein Ordner; gelöscht werden hier nur einzelne Dateien.")
        doc = self._file(who, s, parts, path)
        if doc is None:
            raise Refused(f"{path} gibt es nicht (oder nicht für dich).")
        have = doc.get("sha")
        if revision in (None, ""):
            raise Refused(f"Löschen nennt die Revision, die gelesen wurde (jetzt {str(have)[:12]}).")
        if str(revision) != have:
            raise Refused(f"Die Datei hat sich geändert: gelesen war Revision {str(revision)[:12]}, "
                          f"jetzt ist es {str(have)[:12]}. Erst neu lesen.")
        rel = "/".join(parts)
        st, out, _, _ = self.call(who, "DELETE", f"/repos/{s}/contents/{q(parts)}",
                                  {"sha": have, "message": f"{title or rel} gelöscht\n\n{TRAILER}"})
        if st == 409:
            raise Refused("Die Datei hat sich eben geändert. Erst neu lesen.")
        if st in (403, 404):
            raise Refused("Forgejo erlaubt dir das nicht (oder das Repository ist nicht sichtbar).")
        if st not in (200, 204):
            raise Refused(f"Löschen ging nicht: Forgejo antwortet {st}.")
        return {"store": s, "path": "/" + rel, "removed": True,
                "commit": ((out or {}).get("commit") or {}).get("sha"),
                "note": "Die Datei steht weiter in der Historie des Repositorys."}

    def _tree(self, who, s):
        r = self.repo(who, s)
        branch = r.get("default_branch") or "main"
        if r.get("empty"):
            return [], False
        doc, _ = self.get(who, f"/repos/{s}/git/trees/{urllib.parse.quote(branch, safe='')}"
                               "?recursive=true&per_page=10000", "Inhalt")
        return doc.get("tree") or [], bool(doc.get("truncated"))

    def search(self, who, store, query, path="/"):
        qtext = str(query or "").strip()
        if not qtext:
            raise Refused("Wonach suchen? query fehlt.")
        parts = split_path(path)
        s = check_store(store)
        base = "/".join(parts)
        tree, truncated = self._tree(who, s)
        needle = qtext.lower()
        hits, seen, scan = [], set(), []
        for e in tree:
            p = e.get("path") or ""
            if e.get("type") != "blob" or any(x.startswith(".") for x in p.split("/")):
                continue
            if base and not (p == base or p.startswith(base + "/")):
                continue
            if needle in p.lower():
                hits.append({"path": "/" + p, "title": p.rsplit("/", 1)[-1], "snippet": "(Name)"})
                seen.add(p)
            elif is_text_name(p) and (e.get("size") or 0) <= SCAN_BYTES:
                scan.append(p)
        md_first = sorted(scan, key=lambda p: (not p.lower().endswith(MD_EXT), p))
        read = 0
        for p in md_first[:SCAN_FILES]:
            st, doc = self.contents(who, s, p.split("/"))
            read += 1
            if st != 200 or not isinstance(doc, dict):
                continue
            try:
                text = base64.b64decode(doc.get("content") or "").decode("utf-8")
            except (ValueError, UnicodeDecodeError):
                continue
            i = text.lower().find(needle)
            if i >= 0:
                snip = " ".join(text[max(0, i - 80):i + 160].split())
                hits.append({"path": "/" + p, "title": p.rsplit("/", 1)[-1], "snippet": snip[:300]})
        note = (f"Forgejo hat keine Volltextsuche in seiner Schnittstelle: gesucht in allen "
                f"Datei- und Ordnernamen und im Text von {read} von {len(scan)} Textdateien "
                "(Markdown zuerst).")
        if truncated:
            note += " Das Repository ist so groß, dass Forgejo nicht alle Namen geliefert hat."
        return {"store": s, "query": qtext, "hits": hits, "note": note}

    def may(self, who, store, path="/"):
        s = check_store(store)
        try:
            r = self.repo(who, s)
        except Refused:
            return {"read": False, "create": False, "update": False, "remove": False}
        perm = r.get("permissions") or {}
        readable = bool(perm.get("pull"))
        parts = split_path(path)
        if parts and readable:
            st, _ = self.contents(who, s, parts)
            exists = st == 200
        else:
            exists = True
        push = bool(perm.get("push")) and not r.get("archived")
        return {"read": readable and exists, "create": push, "update": push and exists,
                "remove": push and exists}

    def entry(self, who, store):
        s = check_store(store)
        st, doc = self.contents(who, s, [])
        if st != 200 or not isinstance(doc, list):
            return {"store": s, "path": None}
        for want in ("readme.md", "index.md", "readme.markdown", "readme"):
            for e in doc:
                if e.get("type") == "file" and (e.get("name") or "").lower() == want:
                    return {"store": s, "path": "/" + e["name"], "title": e["name"]}
        return {"store": s, "path": None}

    def create_store(self, who, title, area=None):
        name = str(title or "").strip()
        slug = slugify(name)
        if not slug:
            raise Refused("Ein Repository braucht einen Titel.")
        body = {"name": slug, "description": name[:255], "private": True, "auto_init": True,
                "default_branch": "main"}
        login = self.login_of(who)
        if area and str(area).strip() != login:
            a = str(area).strip()
            if not AREA.match(a):
                raise Refused(f"Bereich „{area}“ ist kein Konto- oder Organisationsname.")
            path = f"/orgs/{a}/repos"
        else:
            path = "/user/repos"
        st, doc, _, _ = self.call(who, "POST", path, body)
        if st == 409:
            raise Refused(f"Ein Repository „{slug}“ gibt es dort schon.")
        if st in (403, 404):
            raise Refused("Forgejo erlaubt dir nicht, dort ein Repository anzulegen.")
        if st not in (200, 201):
            raise Refused(f"Repository anlegen ging nicht: Forgejo antwortet {st}.")
        return {"id": doc["full_name"], "title": doc.get("name"), "private": bool(doc.get("private"))}


# --- die MCP-Tür ---------------------------------------------------------------
STR = {"type": "string"}


def register(door, conn):
    """Meldet die Verben als Werkzeuge mit festen Namen an (oaap.work.stores/1)."""
    import mcpdoor

    def wrap(fn):
        def run(args, who):
            try:
                return fn(args, who)
            except Refused as e:
                raise mcpdoor.Refused(str(e))
        return run

    def t(name, title, desc, props, required=(), read_only=True):
        def deco(fn):
            door.tool(name, title, desc, props, required, read_only=read_only)(wrap(fn))
            return fn
        return deco

    store = {"type": "string", "description": "Repository als besitzer/name (aus stores_stores)"}
    path = {"type": "string", "description": "Pfad /ordner/datei.md, / für das Repository"}

    @t("stores_about", "Was dieser Konnektor kann", "Art, Fassung und Fähigkeiten (oaap.work.stores/1).", {})
    def _a(a, w):
        return conn.about(w)

    @t("stores_areas", "Konten und Organisationen", "Dein Konto und die Organisationen, in denen du bist.", {})
    def _ar(a, w):
        return conn.areas(w)

    @t("stores_stores", "Repositories", "Die Repositories, die du sehen darfst; optional eines Kontos "
       "oder einer Organisation.", {"area": STR, "offset": {"type": "integer"}})
    def _s(a, w):
        return conn.stores(w, a.get("area"), a.get("offset") or 0)

    @t("stores_list", "Inhalt eines Ordners", "Ordner und Dateien in einem Ordner des Repositorys.",
       {"store": store, "path": path}, ("store",))
    def _l(a, w):
        return conn.list(w, a.get("store"), a.get("path") or "/")

    @t("stores_read", "Datei lesen", "Eine Textdatei ganz: Text, Revision, letzter Autor.",
       {"store": store, "path": path}, ("store", "path"))
    def _r(a, w):
        return conn.read(w, a.get("store"), a.get("path"))

    @t("stores_write", "Datei schreiben", "Legt eine Datei an oder ersetzt ihren Text, als du, mit "
       "einem Commit; eine bestehende nur mit der gelesenen Revision.",
       {"store": store, "path": path, "text": STR, "revision": STR, "title": STR},
       ("store", "path", "text"), read_only=False)
    def _w(a, w):
        return conn.write(w, a.get("store"), a.get("path"), a.get("text"), a.get("revision"), a.get("title"))

    @t("stores_folder", "Ordner anlegen", "Legt einen Ordner an (mit README.md), als du.",
       {"store": store, "path": path, "title": STR}, ("store", "path"), read_only=False)
    def _f(a, w):
        return conn.folder(w, a.get("store"), a.get("path"), a.get("title"))

    @t("stores_search", "Suchen", "Sucht in Datei- und Ordnernamen und im Text der Dateien, als du.",
       {"store": store, "query": STR, "path": path}, ("store", "query"))
    def _q(a, w):
        return conn.search(w, a.get("store"), a.get("query"), a.get("path") or "/")

    @t("stores_may", "Was darf ich hier", "Ob du hier lesen, anlegen, ändern, löschen darfst -- sagt Forgejo.",
       {"store": store, "path": path}, ("store",))
    def _m(a, w):
        return conn.may(w, a.get("store"), a.get("path") or "/")

    @t("stores_entry", "Einstieg", "Die Datei, mit der man in diesem Repository beginnt (README).",
       {"store": store}, ("store",))
    def _e(a, w):
        return conn.entry(w, a.get("store"))

    @t("stores_move", "Verschieben", "Verschiebt oder benennt eine Datei oder einen Ordner um, in einem "
       "Commit, als du; to ist der neue Pfad oder ein bestehender Ordner.",
       {"store": store, "path": path, "to": path, "title": STR}, ("store", "path", "to"), read_only=False)
    def _mv(a, w):
        return conn.move(w, a.get("store"), a.get("path"), a.get("to"), a.get("title"))

    @t("stores_remove", "Datei löschen", "Löscht eine Datei mit der gelesenen Revision, als du; die "
       "Historie behält sie. Keine Ordner.",
       {"store": store, "path": path, "revision": STR, "title": STR}, ("store", "path", "revision"),
       read_only=False)
    def _rm(a, w):
        return conn.remove(w, a.get("store"), a.get("path"), a.get("revision"), a.get("title"))

    @t("stores_create_store", "Repository anlegen", "Legt ein neues privates Repository an, als du; "
       "optional in einer Organisation.", {"title": STR, "area": STR}, ("title",), read_only=False)
    def _c(a, w):
        return conn.create_store(w, a.get("title"), a.get("area"))
