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

Geprüft wird nur der Schlüssel (`Authorization: Bearer <OAAP_SETUP_KEY>`);
Identitäts-Kopfzeilen liest diese Tür nie. Den Akteur nennt die Plattform in
`X-OAAP-Setup-Actor`; er steht in der Beschreibung der Organisation.
"""
import hmac
import json
import re
import urllib.parse

KINDS = ["area"]
ITEM_FIELDS = {"kind", "id", "title", "owner", "visibility"}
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


# --- die Tür ----------------------------------------------------------------------------
def get(fj, kind, id_):
    if not kind:
        return 200, {"v": 1, "kinds": KINDS}
    if kind not in KINDS:
        return 400, {"v": 1, "error": f"unbekannte Art {kind!r}", "kinds": KINDS}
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
            if is_remove:
                res, note = "refused", ("Organisationen benennt und löscht der Owner in Forgejo "
                                        "(RFC-0131) -- die Tür nimmt keine weg")
            else:
                bad = invalid(it)
                res, note = ("refused", bad) if bad else _make(fj, it, dry, actor)
        except Unavailable as e:
            res, note = "refused", str(e)
        results.append({"kind": kind, "id": id_, "result": res, "note": note})
    return 200, {"v": 1, "results": results}
