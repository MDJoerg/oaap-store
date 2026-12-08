"""Die Einrichtungstür des Forgejo-Konnektors (RFC-0104 §3.1; RFC-0131 §2).

Eine Art: `area` -- eine Organisation in Forgejo für das Unternehmen oder ein
Team des Mandanten, angelegt für ihren ersten Owner.

    {"kind": "area", "id": "pxx-vertrieb", "title": "Vertrieb", "owner": "anna"}

- `id` ist der Name der Organisation. Die Namensregel des Mandanten (Mandant
  oder `<mandant>-<kurzname>`, RFC-0131 D5) prüft die Plattform vorher; diese
  Tür prüft nur, was Forgejo verlangt: 1–40 Zeichen aus a–z, 0–9 und `-`.
- `owner` ist der Login einer Person, die sich schon einmal über den
  Anmeldedienst in Forgejo angemeldet hat (D7: sonst ein Satz, kein Konto in
  ihrem Namen). Ein lokales Konto (ohne Anmeldequelle) zählt nicht.
- `visibility` ist `private` (Vorgabe, D6) oder `limited`.

Angelegt wird über den Admin-Weg `POST /admin/users/{owner}/orgs` (D4,
gemessen 05.12.2026): danach ist der Owner allein im Team *Owners*, das
technische Konto ist nicht Mitglied. Ab da führt die Organisation ihre
Mitglieder selbst (D1). Gibt es den Namen schon, ist das `present` -- die Tür
ändert nie eine bestehende Organisation und löscht keine (`remove` lehnt sie
ab: umbenennen und löschen tut der Owner in Forgejo).

Zweite Art (+oaap.5, RFC-0146 §13): `repo` -- ein privates Repository in einer
Organisation, mit einem schreibenden und optional einem lesenden
Deploy-Schlüssel (öffentliche SSH-Schlüssel, nie ein Geheimnis):

    {"kind": "repo", "id": "inv1/halle", "title": "Flows der Halle",
     "writer": "ssh-ed25519 AAAA... oaap-node-red ...",
     "reader": "ssh-ed25519 AAAA... oaap-node-red ..."}

- Die Organisation muss es geben (Art `area`); die Tür legt keine an.
- Die Schlüssel heißen in Forgejo `oaap-writer` und `oaap-reader`. Ein anderer
  Schlüssel unter demselben Namen wird ersetzt (eine Instanz wurde neu
  aufgesetzt), ein gleicher bleibt; andere Deploy-Schlüssel rührt die Tür nie an.
- Git spricht SSH nur intern (OAAP_FORGEJO_INTERNAL_SSH): die Plattform
  verbindet die Instanz über einen App-Link (RFC-0016), kein Port ist offen.
- `remove` lehnt ab: ein Repository löscht der Owner in Forgejo.

Geprüft wird nur der Schlüssel (`Authorization: Bearer <OAAP_SETUP_KEY>`);
Identitäts-Kopfzeilen liest diese Tür nie. Den Akteur nennt die Plattform in
`X-OAAP-Setup-Actor`; er steht in der Beschreibung der Organisation.
"""
import hmac
import json
import re
import urllib.parse

KINDS = ["area", "repo"]
ITEM_FIELDS = {"kind", "id", "title", "owner", "visibility"}
REPO_FIELDS = {"kind", "id", "title", "writer", "reader"}
REPO_ID = re.compile(r"^([a-z0-9](?:[a-z0-9-]{0,38}[a-z0-9])?)/([A-Za-z0-9][A-Za-z0-9._-]{0,99})$")
PUBKEY = re.compile(r"^(ssh-ed25519|ecdsa-sha2-nistp256|ssh-rsa) ([A-Za-z0-9+/]{40,800}={0,3})(?: [\x20-\x7e]{0,200})?$")
KEY_TITLES = {"writer": "oaap-writer", "reader": "oaap-reader"}
SECRET_FIELDS = ("key", "token", "secret", "password", "credentials")
VISIBILITY = ("private", "limited")
NAME = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,38}[a-z0-9])?$")
LOGIN = re.compile(r"^[A-Za-z0-9_.-]{1,40}$")
MAX_ITEMS = 50
MAX_LIST = 200


class Malformed(Exception):
    pass


class Unavailable(Exception):
    """Forgejo antwortet nicht so, dass die Tür etwas sagen kann."""


def authorized(headers, env):
    want = (env.get("OAAP_SETUP_KEY") or "").strip()
    if not want:
        return False
    got = headers.get("Authorization", "") or ""
    if not got.startswith("Bearer "):
        return False
    return hmac.compare_digest(got[len("Bearer "):].strip().encode("utf-8"), want.encode("utf-8"))


def actor_of(headers):
    a = re.sub(r"[\x00-\x1f\x7f]", "", headers.get("X-OAAP-Setup-Actor", "") or "")
    return a.strip()[:120] or "?"


# --- Forgejo, als technischer Administrator (nie an Inhalten) ------------------------
def _org(fj, name):
    st, doc, _ = fj.request("GET", f"/orgs/{urllib.parse.quote(name, safe='')}")
    if st == 200 and isinstance(doc, dict):
        return doc
    if st == 404:
        return None
    if st == 403:
        raise Unavailable(f"Forgejo antwortet 403 auf die Frage nach „{name}“ -- dem Konnektor "
                          "fehlt ein Recht (read:organization); der Dienst oaap muss einmal neu "
                          "starten, dann holt er sich den Schlüssel neu")
    raise Unavailable(f"Forgejo antwortet {st} auf die Frage nach „{name}“")


def _owners(fj, name):
    """Die Logins im Team Owners -- wer die Organisation heute führt."""
    st, teams, _ = fj.request("GET", f"/orgs/{urllib.parse.quote(name, safe='')}/teams?limit=50")
    if st != 200 or not isinstance(teams, list):
        return []
    for t in teams:
        if t.get("name") == "Owners":
            st, mem, _ = fj.request("GET", f"/teams/{t['id']}/members?limit=50")
            if st == 200 and isinstance(mem, list):
                return sorted(m.get("login") for m in mem if m.get("login"))
    return []


def _row(fj, doc):
    name = doc.get("username") or doc.get("name")
    return {"id": name, "title": doc.get("full_name") or name,
            "visibility": doc.get("visibility") or "", "owners": _owners(fj, name)}


def _owner_problem(fj, owner):
    """Ein Satz, wenn `owner` nicht Owner werden kann; sonst None."""
    st, u, _ = fj.request("GET", f"/users/{urllib.parse.quote(owner, safe='')}")
    if st == 404:
        return (f"„{owner}“ hat noch kein Konto in Forgejo -- die Person muss sich einmal über "
                "den Anmeldedienst in Forgejo angemeldet haben")
    if st != 200 or not isinstance(u, dict):
        raise Unavailable(f"Forgejo antwortet {st} auf die Frage nach „{owner}“")
    if not u.get("source_id") or not u.get("login_name"):
        return (f"„{owner}“ ist in Forgejo ein lokales Konto, keines aus dem Anmeldedienst -- "
                "Owner wird nur eine Person des Mandanten")
    if u.get("prohibit_login") or u.get("active") is False:
        return f"das Konto „{owner}“ ist in Forgejo gesperrt"
    return None


# --- Prüfen des Rumpfs ------------------------------------------------------------------
def parse(body):
    try:
        msg = json.loads(body or b"")
    except ValueError:
        raise Malformed("kein JSON")
    if not isinstance(msg, dict) or msg.get("v") != 1:
        raise Malformed("erwartet ein Objekt mit v: 1")
    items, remove = msg.get("items"), msg.get("remove")
    if (items is None) == (remove is None):
        raise Malformed("genau eines von items oder remove")
    lst = items if items is not None else remove
    if not isinstance(lst, list) or len(lst) > MAX_ITEMS:
        raise Malformed(f"items/remove ist eine Liste (höchstens {MAX_ITEMS})")
    for it in lst:
        if not isinstance(it, dict) or not isinstance(it.get("kind"), str) \
                or not isinstance(it.get("id"), str):
            raise Malformed("jeder Eintrag ist ein Objekt mit kind und id (Text)")
    dry = msg.get("dry", False)
    if not isinstance(dry, bool):
        raise Malformed("dry ist true oder false")
    return lst, items is None, dry


def invalid(it):
    """Ein Satz, wenn der Eintrag nicht geht; sonst None."""
    bad = sorted(k for k in it if isinstance(k, str) and k.lower() in SECRET_FIELDS)
    if bad:
        return f"Geheimnisse nie über die Einrichtungstür ({', '.join(bad)})"
    if it["kind"] not in KINDS:
        return f"unbekannte Art {it['kind']!r} (diese App kennt {', '.join(KINDS)})"
    if it["kind"] == "repo":
        return invalid_repo(it)
    extra = sorted(set(it) - ITEM_FIELDS)
    if extra:
        return f"unbekannte Felder: {', '.join(extra)}"
    if not NAME.match(it["id"]):
        return "id ist der Name der Organisation: 1–40 Zeichen aus a–z, 0–9 und -"
    if not isinstance(it.get("owner"), str) or not LOGIN.match(it["owner"]):
        return "owner ist der Login der Person, die die Organisation führen soll"
    t = it.get("title", "")
    if not isinstance(t, str) or len(t) > 120 or re.search(r"[\x00-\x1f\x7f]", t):
        return "title ist ein Text bis 120 Zeichen"
    if it.get("visibility", "private") not in VISIBILITY:
        return f"visibility ist {' oder '.join(VISIBILITY)}"
    return None


def invalid_repo(it):
    extra = sorted(set(it) - REPO_FIELDS)
    if extra:
        return f"unbekannte Felder: {', '.join(extra)}"
    if not REPO_ID.match(it["id"]):
        return "id ist <organisation>/<repository> (a–z, 0–9, - für die Organisation)"
    if not isinstance(it.get("writer"), str) or not PUBKEY.match(it["writer"].strip()):
        return "writer ist ein öffentlicher SSH-Schlüssel (ssh-ed25519 ...)"
    if "reader" in it and (not isinstance(it["reader"], str) or not PUBKEY.match(it["reader"].strip())):
        return "reader ist ein öffentlicher SSH-Schlüssel (ssh-ed25519 ...)"
    if "reader" in it and _key_body(it["reader"]) == _key_body(it["writer"]):
        return "writer und reader müssen verschiedene Schlüssel sein"
    t = it.get("title", "")
    if not isinstance(t, str) or len(t) > 120 or re.search(r"[\x00-\x1f\x7f]", t):
        return "title ist ein Text bis 120 Zeichen"
    return None


def _key_body(k):
    """Art und Base64 eines öffentlichen Schlüssels, ohne Kommentar."""
    parts = (k or "").strip().split()
    return " ".join(parts[:2])


def _q(s):
    return urllib.parse.quote(s, safe="")


def _repo(fj, org, name):
    st, doc, _ = fj.request("GET", f"/repos/{_q(org)}/{_q(name)}")
    if st == 200 and isinstance(doc, dict):
        return doc
    if st == 404:
        return None
    raise Unavailable(f"Forgejo antwortet {st} auf die Frage nach „{org}/{name}“")


def _keys(fj, org, name):
    st, keys, _ = fj.request("GET", f"/repos/{_q(org)}/{_q(name)}/keys?limit=50")
    if st != 200 or not isinstance(keys, list):
        raise Unavailable(f"Forgejo nennt die Deploy-Schlüssel nicht ({st})")
    return keys


def _key_rows(keys):
    return [{"title": k.get("title"), "read_only": bool(k.get("read_only")),
             "fingerprint": k.get("fingerprint") or ""}
            for k in keys if k.get("title") in KEY_TITLES.values()]


def get_repo(fj, id_):
    m = REPO_ID.match(id_ or "")
    if not m:
        return 400, {"v": 1, "error": "id ist <organisation>/<repository>"}
    org, name = m.group(1), m.group(2)
    doc = _repo(fj, org, name)
    if not doc:
        return 200, {"v": 1, "kind": "repo", "id": id_, "state": "absent", "ready": False,
                     "note": "kein Repository dieses Namens"}
    return 200, {"v": 1, "kind": "repo", "id": id_, "state": "present", "ready": True,
                 "ssh_path": f"{org}/{name}.git", "private": bool(doc.get("private")),
                 "keys": _key_rows(_keys(fj, org, name))}


def _make_repo(fj, it, dry, actor):
    org, name = REPO_ID.match(it["id"]).groups()
    if not _org(fj, org):
        return "refused", (f"die Organisation „{org}“ gibt es nicht -- erst den Bereich anlegen "
                           "(Art area)")
    notes = []
    have = _repo(fj, org, name)
    if not have:
        if dry:
            notes.append(f"würde „{org}/{name}“ (privat) anlegen")
        else:
            body = {"name": name, "private": True, "auto_init": False,
                    "description": ((it.get("title") or "").strip()
                                    or f"Angelegt über OAAP von {actor}")[:255]}
            st, doc, _ = fj.request("POST", f"/orgs/{_q(org)}/repos", body)
            if st == 409 and _repo(fj, org, name):
                pass
            elif st not in (200, 201):
                return "refused", (f"Forgejo legte das Repository nicht an ({st}: "
                                   f"{(doc or {}).get('message', '')})")
            else:
                notes.append(f"Repository „{org}/{name}“ (privat) angelegt")
    keys = _keys(fj, org, name) if have or not dry else []
    changed = not have
    for role, title in KEY_TITLES.items():
        want = it.get(role)
        if not want:
            continue
        cur = [k for k in keys if k.get("title") == title]
        if any(_key_body(k.get("key")) == _key_body(want) for k in cur):
            continue
        changed = True
        if dry:
            notes.append(f"würde {title} {'ersetzen' if cur else 'eintragen'}")
            continue
        for k in cur:
            fj.request("DELETE", f"/repos/{_q(org)}/{_q(name)}/keys/{k['id']}")
        st, doc, _ = fj.request("POST", f"/repos/{_q(org)}/{_q(name)}/keys",
                                {"title": title, "key": _key_body(want),
                                 "read_only": role == "reader"})
        if st not in (200, 201):
            return "refused", (f"Forgejo nahm {title} nicht ({st}: {(doc or {}).get('message', '')}) "
                               "-- ein Schlüssel kann in Forgejo nur einmal als Konto-Schlüssel stehen")
        notes.append(f"{title} {'ersetzt' if cur else 'eingetragen'}"
                     f"{' (nur lesen)' if role == 'reader' else ' (schreiben)'}")
    if not changed:
        return "present", f"„{org}/{name}“ mit diesen Schlüsseln gibt es schon"
    return ("would_make" if dry else "made"), "; ".join(notes)


# --- die Tür ----------------------------------------------------------------------------
def get(fj, kind, id_):
    if not kind:
        return 200, {"v": 1, "kinds": KINDS}
    if kind not in KINDS:
        return 400, {"v": 1, "error": f"unbekannte Art {kind!r}", "kinds": KINDS}
    if kind == "repo":
        if not id_:
            return 400, {"v": 1, "error": "repo braucht id=<organisation>/<repository>"}
        return get_repo(fj, id_)
    if not id_:
        st, orgs, _ = fj.request("GET", f"/admin/orgs?limit={MAX_LIST}")
        if st != 200 or not isinstance(orgs, list):
            raise Unavailable(f"Forgejo nennt die Organisationen nicht ({st})")
        return 200, {"v": 1, "kind": kind, "items": [_row(fj, o) for o in orgs]}
    if not NAME.match(id_):
        return 400, {"v": 1, "error": "id ist der Name einer Organisation"}
    doc = _org(fj, id_)
    if doc:
        return 200, {"v": 1, "kind": kind, "id": id_, "state": "present", "ready": True,
                     **{k: v for k, v in _row(fj, doc).items() if k != "id"}}
    return 200, {"v": 1, "kind": kind, "id": id_, "state": "absent", "ready": False,
                 "note": "keine Organisation dieses Namens"}


def _make(fj, it, dry, actor):
    name, owner = it["id"], it["owner"]
    have = _org(fj, name)
    if have:
        owners = _owners(fj, name)
        return "present", (f"die Organisation „{name}“ gibt es schon (Owner: "
                           f"{', '.join(owners) or 'unbekannt'}) -- sie bleibt, wie sie ist")
    why = _owner_problem(fj, owner)
    if why:
        return "refused", why
    vis = it.get("visibility", "private")
    if dry:
        return "would_make", f"würde „{name}“ ({vis}) für {owner} anlegen"
    body = {"username": name, "full_name": (it.get("title") or name).strip()[:120],
            "visibility": vis,
            "description": f"Angelegt über OAAP von {actor} für {owner}"[:255]}
    st, doc, _ = fj.request("POST", f"/admin/users/{urllib.parse.quote(owner, safe='')}/orgs", body)
    if st == 422 and _org(fj, name):
        return "present", f"die Organisation „{name}“ gibt es schon -- sie bleibt, wie sie ist"
    if st == 422:
        return "refused", f"Forgejo nimmt den Namen „{name}“ nicht ({(doc or {}).get('message', '')})"
    if st == 403:
        return "refused", ("dem Konnektor fehlt das Recht write:admin -- der Dienst oaap muss "
                           "einmal neu starten, dann holt er sich den Schlüssel neu")
    if st not in (200, 201):
        return "refused", f"Forgejo legte die Organisation nicht an ({st})"
    return "made", f"Organisation „{name}“ ({vis}), Owner {owner}"


def post(fj, body, actor):
    lst, is_remove, dry = parse(body)
    results = []
    for it in lst:
        kind, id_ = it["kind"], it["id"]
        try:
            if is_remove and kind == "repo":
                res, note = "refused", ("ein Repository löscht der Owner in Forgejo "
                                        "(RFC-0146 §13) -- die Tür nimmt keines weg")
            elif is_remove:
                res, note = "refused", ("Organisationen benennt und löscht der Owner in Forgejo "
                                        "(RFC-0131) -- die Tür nimmt keine weg")
            else:
                bad = invalid(it)
                if bad:
                    res, note = "refused", bad
                elif kind == "repo":
                    res, note = _make_repo(fj, it, dry, actor)
                else:
                    res, note = _make(fj, it, dry, actor)
        except Unavailable as e:
            res, note = "refused", str(e)
        results.append({"kind": kind, "id": id_, "result": res, "note": note})
    return 200, {"v": 1, "results": results}
