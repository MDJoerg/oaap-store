"""Der Ablagen-Konnektor gegen ein nachgebautes Forgejo (ohne Netz).

    py -3 -m unittest test_stores      (im Ordner apps/forgejo/oaap)
"""
import base64
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import mcpdoor  # noqa: E402
import stores  # noqa: E402

ISS = "https://auth.example/realms/t"


def b64(s):
    return base64.b64encode(s.encode()).decode()


class FakeForgejo:
    """anna besitzt anna/notizen (privat); bert sieht es nicht. Beide sehen org/team
    (anna mit push, bert nur pull)."""

    def __init__(self):
        self.users = [{"login": "anna", "login_name": "sub-anna", "source_id": 1},
                      {"login": "bert", "login_name": "sub-bert", "source_id": 1},
                      {"login": "lokal", "login_name": "", "source_id": 0},
                      {"login": "gesperrt", "login_name": "sub-zu", "source_id": 1, "prohibit_login": True},
                      {"login": "d1", "login_name": "sub-doppelt", "source_id": 1},
                      {"login": "d2", "login_name": "sub-doppelt", "source_id": 2}]
        self.repos = {"anna/notizen": {"owner": "anna", "perm": {"anna": "push"}, "files": {
                          "README.md": "# Notizen\n", "stand.md": "# Stand\n\nerste Fassung\n",
                          "ordner/tief.md": "tief unten mit Kuchen\n", "bild.png": "\x89PNG"}},
                      "org/team": {"owner": "org", "perm": {"anna": "push", "bert": "pull"}, "files": {
                          "README.md": "# Team\n"}}}
        self.sha = {}
        self.calls = []

    def sha_of(self, repo, path):
        return "s%08x" % (hash((repo, path, self.repos[repo]["files"][path])) & 0xffffffff)

    def version(self):
        return "15.0.11+gitea-1.22.0"

    def request(self, method, path, body=None, sudo=None):
        self.calls.append((method, path, sudo))
        base, _, query = path.partition("?")
        if base == "/admin/users":
            assert sudo is None
            ln = dict(p.split("=", 1) for p in query.split("&") if "=" in p).get("login_name")
            return 200, [u for u in self.users if u["login_name"] == ln], {}
        assert sudo, f"Inhaltsaufruf ohne Sudo: {method} {path}"
        if base == "/user":
            return 200, {"login": sudo, "full_name": sudo.title()}, {}
        if base == "/user/orgs":
            return 200, [{"username": "org", "full_name": "Organisation"}], {}
        if base == "/user/repos" and method == "GET":
            rows = [self._repo_doc(k, sudo) for k, r in self.repos.items() if sudo in r["perm"]]
            return 200, rows, {"X-Total-Count": str(len(rows))}
        if base in ("/user/repos", "/orgs/org/repos") and method == "POST":
            owner = sudo if base == "/user/repos" else "org"
            if owner == "org" and self.repos["org/team"]["perm"].get(sudo) != "push":
                return 403, {}, {}
            key = f"{owner}/{body['name']}"
            if key in self.repos:
                return 409, {}, {}
            self.repos[key] = {"owner": owner, "perm": {sudo: "push"}, "files": {"README.md": "# x\n"}}
            return 201, self._repo_doc(key, sudo), {}
        parts = base.split("/")
        if parts[1] != "repos":
            return 404, {}, {}
        key = parts[2] + "/" + parts[3]
        r = self.repos.get(key)
        if not r or sudo not in r["perm"]:
            return 404, {}, {}
        if len(parts) == 4:
            return 200, self._repo_doc(key, sudo), {}
        rest = "/".join(parts[4:])
        import urllib.parse
        if rest == "commits":
            return 200, [{"commit": {"author": {"name": "Anna Person"}}}], {}
        if rest.startswith("git/trees/"):
            tree = [{"path": p, "type": "blob", "size": len(c)} for p, c in r["files"].items()]
            return 200, {"tree": tree, "truncated": False}, {}
        if rest == "contents" and method == "POST":
            if r["perm"][sudo] != "push":
                return 403, {}, {}
            files = r["files"]
            ops = body["files"]
            for op in ops:
                if op["operation"] != "update" or op["from_path"] not in files \
                        or op["sha"] != self.sha_of(key, op["from_path"]):
                    return 409, {}, {}
                if op["path"] in files:
                    return 422, {}, {}
            for op in ops:
                del files[op["from_path"]]
                files[op["path"]] = base64.b64decode(op["content"]).decode()
            self.last_message = body.get("message")
            self.commits = getattr(self, "commits", 0) + 1
            return 201, {"files": [], "commit": {"sha": "c9"}}, {}
        if rest == "contents" or rest.startswith("contents/"):
            fp = urllib.parse.unquote(rest[len("contents/"):]) if rest != "contents" else ""
            files = r["files"]
            if method == "DELETE":
                if r["perm"][sudo] != "push":
                    return 403, {}, {}
                if fp not in files:
                    return 404, {}, {}
                if body.get("sha") != self.sha_of(key, fp):
                    return 409, {}, {}
                del files[fp]
                self.last_message = body.get("message")
                return 200, {"commit": {"sha": "c8"}}, {}
            if method == "GET":
                if fp in files:
                    return 200, {"type": "file", "name": fp.rsplit("/", 1)[-1], "size": len(files[fp]),
                                 "sha": self.sha_of(key, fp), "content": b64(files[fp]),
                                 "last_commit_sha": "c1", "last_commit_when": "2026-11-24T20:00:00Z",
                                 "html_url": f"https://git.example/{key}/src/branch/main/{fp}"}, {}
                pre = fp + "/" if fp else ""
                kids = {}
                for p in files:
                    if p.startswith(pre):
                        head = p[len(pre):].split("/")
                        kids[head[0]] = "dir" if len(head) > 1 else "file"
                if not kids:
                    return 404, {}, {}
                return 200, [{"name": n, "type": t, "size": 1} for n, t in sorted(kids.items())], {}
            if r["perm"][sudo] != "push":
                return 403, {}, {}
            text = base64.b64decode(body["content"]).decode()
            if method == "POST":
                if fp in files:
                    return 422, {}, {}
                files[fp] = text
                return 201, {"content": {"sha": self.sha_of(key, fp)}, "commit": {"sha": "c2"}}, {}
            if method == "PUT":
                if fp not in files:
                    return 404, {}, {}
                if body.get("sha") != self.sha_of(key, fp):
                    return 409, {}, {}
                files[fp] = text
                self.last_message = body.get("message")
                return 200, {"content": {"sha": self.sha_of(key, fp)}, "commit": {"sha": "c3"}}, {}
        return 404, {}, {}

    def _repo_doc(self, key, who):
        r = self.repos[key]
        p = r["perm"].get(who)
        return {"full_name": key, "name": key.split("/")[1], "owner": {"login": r["owner"]},
                "private": True, "default_branch": "main", "empty": False,
                "permissions": {"pull": bool(p), "push": p == "push", "admin": False}}


def who(sub, iss=ISS, user="x"):
    return {"user": user, "idp": f"{iss} {sub}" if sub else ""}


ANNA, BERT = who("sub-anna"), who("sub-bert")


class ConnectorTest(unittest.TestCase):
    def setUp(self):
        self.fj = FakeForgejo()
        self.c = stores.Connector(self.fj, {"OAAP_OIDC_ISSUER": ISS})

    def refuses(self, fn, *a, text=""):
        with self.assertRaises(stores.Refused) as cm:
            fn(*a)
        self.assertIn(text, str(cm.exception))
        return str(cm.exception)

    # --- wer -----------------------------------------------------------------
    def test_person_mapped_by_sub(self):
        self.assertEqual(self.c.login_of(ANNA), "anna")
        self.assertEqual(self.c.login_of(BERT), "bert")

    def test_bait_without_person(self):
        self.refuses(self.c.stores, {"user": "", "idp": ""}, text="Ohne Person")
        self.refuses(self.c.stores, who(""), text="Ohne Person")

    def test_bait_other_issuer(self):
        self.refuses(self.c.stores, who("sub-anna", iss="https://evil/realms/t"), text="anderen Realm")

    def test_bait_local_account_is_never_a_person(self):
        self.refuses(self.c.stores, who(""), text="Ohne Person")
        self.refuses(self.c.stores, who("unbekannt"), text="noch kein Konto")

    def test_locked_and_ambiguous(self):
        self.refuses(self.c.stores, who("sub-zu"), text="gesperrt")
        self.refuses(self.c.stores, who("sub-doppelt"), text="mehr als ein Konto")

    def test_every_content_call_carries_sudo(self):
        self.c.stores(ANNA)
        self.c.read(ANNA, "anna/notizen", "/stand.md")
        self.c.list(ANNA, "anna/notizen", "/")
        for method, path, sudo in self.fj.calls:
            if not path.startswith("/admin/"):
                self.assertEqual(sudo, "anna", path)

    def test_login_cached(self):
        self.c.stores(ANNA)
        self.c.stores(ANNA)
        self.assertEqual(sum(1 for _, p, _ in self.fj.calls if p.startswith("/admin/users")), 1)

    # --- lesen ---------------------------------------------------------------
    def test_stores_per_person(self):
        self.assertEqual({s["id"] for s in self.c.stores(ANNA)["stores"]}, {"anna/notizen", "org/team"})
        self.assertEqual({s["id"] for s in self.c.stores(BERT)["stores"]}, {"org/team"})

    def test_areas(self):
        a = self.c.areas(ANNA)["areas"]
        self.assertEqual([x["id"] for x in a], ["anna", "org"])

    def test_list_hides_dotfiles_and_marks_folders(self):
        self.fj.repos["anna/notizen"]["files"][".geheim"] = "x"
        items = self.c.list(ANNA, "anna/notizen", "/")["items"]
        names = {i["name"]: i["kind"] for i in items}
        self.assertEqual(names["ordner"], "folder")
        self.assertEqual(names["stand.md"], "document")
        self.assertNotIn(".geheim", names)
        self.refuses(self.c.list, ANNA, "anna/notizen", "/stand.md", text="Datei, kein Ordner")

    def test_read(self):
        d = self.c.read(ANNA, "anna/notizen", "/stand.md")
        self.assertEqual(d["format"], "markdown")
        self.assertIn("erste Fassung", d["text"])
        self.assertTrue(d["revision"])
        self.assertEqual(d["updated_by"], "Anna Person")
        self.refuses(self.c.read, ANNA, "anna/notizen", "/ordner", text="Ordner")
        self.refuses(self.c.read, ANNA, "anna/notizen", "/fehlt.md", text="gibt es nicht")

    def test_bait_other_persons_private_repo(self):
        self.refuses(self.c.read, BERT, "anna/notizen", "/stand.md", text="nicht")
        self.refuses(self.c.list, BERT, "anna/notizen", "/", text="nicht für dich")
        self.assertEqual(self.c.may(BERT, "anna/notizen")["read"], False)

    def test_bait_paths(self):
        for p in ("/../x", "/.git/config", "/a/./b", "/a\\b"):
            self.refuses(self.c.read, ANNA, "anna/notizen", p, text="geht hier nicht")
        self.refuses(self.c.read, ANNA, "nur-ein-name", "/x", text="besitzer/name")
        self.refuses(self.c.read, ANNA, "a/b/c", "/x", text="besitzer/name")

    # --- schreiben -----------------------------------------------------------
    def test_write_needs_read_revision(self):
        rev = self.c.read(ANNA, "anna/notizen", "/stand.md")["revision"]
        self.refuses(self.c.write, ANNA, "anna/notizen", "/stand.md", "neu", None, text="Revision")
        self.refuses(self.c.write, ANNA, "anna/notizen", "/stand.md", "neu", "s00000000", text="geändert")
        out = self.c.write(ANNA, "anna/notizen", "/stand.md", "# Stand\n\nzweite\n", rev)
        self.assertFalse(out["created"])
        self.assertNotEqual(out["revision"], rev)
        self.assertIn(stores.TRAILER, self.fj.last_message)
        self.refuses(self.c.write, ANNA, "anna/notizen", "/stand.md", "dritte", rev, text="geändert")

    def test_create_file_in_new_folder(self):
        out = self.c.write(ANNA, "anna/notizen", "/neu/unter/a.md", "x\n")
        self.assertTrue(out["created"])
        self.refuses(self.c.write, ANNA, "anna/notizen", "/neu/b.md", "x", "s1", text="nicht mehr")

    def test_bait_write_with_pull_only(self):
        self.refuses(self.c.write, BERT, "org/team", "/neu.md", "x", text="erlaubt dir das nicht")
        m = self.c.may(BERT, "org/team", "/README.md")
        self.assertEqual((m["read"], m["create"], m["update"]), (True, False, False))
        m = self.c.may(ANNA, "org/team", "/README.md")
        self.assertEqual((m["read"], m["create"], m["update"]), (True, True, True))

    def test_folder_makes_readme(self):
        out = self.c.folder(ANNA, "anna/notizen", "/projekte", "Projekte")
        self.assertEqual(out["path"], "/projekte")
        self.assertEqual(self.fj.repos["anna/notizen"]["files"]["projekte/README.md"], "# Projekte\n")
        self.refuses(self.c.folder, ANNA, "anna/notizen", "/ordner", text="gibt es schon")

    # --- verschieben, löschen ------------------------------------------------
    def test_move_document_one_commit(self):
        files = self.fj.repos["anna/notizen"]["files"]
        out = self.c.move(ANNA, "anna/notizen", "/stand.md", "/archiv/stand-alt.md")
        self.assertEqual((out["from"], out["path"], out["kind"], out["files"]),
                         ("/stand.md", "/archiv/stand-alt.md", "document", 1))
        self.assertNotIn("stand.md", files)
        self.assertEqual(files["archiv/stand-alt.md"], "# Stand\n\nerste Fassung\n")
        self.assertEqual(self.fj.commits, 1)
        self.assertIn(stores.TRAILER, self.fj.last_message)

    def test_move_into_existing_folder(self):
        out = self.c.move(ANNA, "anna/notizen", "/stand.md", "/ordner")
        self.assertEqual(out["path"], "/ordner/stand.md")
        self.assertIn("ordner/stand.md", self.fj.repos["anna/notizen"]["files"])

    def test_move_folder_one_commit_binary_kept(self):
        files = self.fj.repos["anna/notizen"]["files"]
        files["ordner/bild.png"] = "\x89PNG"
        out = self.c.move(ANNA, "anna/notizen", "/ordner", "/archiv/ordner-2025")
        self.assertEqual((out["kind"], out["files"]), ("folder", 2))
        self.assertEqual(files["archiv/ordner-2025/tief.md"], "tief unten mit Kuchen\n")
        self.assertEqual(files["archiv/ordner-2025/bild.png"], "\x89PNG")
        self.assertFalse(any(p.startswith("ordner/") for p in files))
        self.assertEqual(self.fj.commits, 1)

    def test_move_refusals(self):
        self.refuses(self.c.move, ANNA, "anna/notizen", "/stand.md", "/README.md", text="gibt es schon")
        self.refuses(self.c.move, ANNA, "anna/notizen", "/fehlt.md", "/x.md", text="gibt es nicht")
        self.refuses(self.c.move, ANNA, "anna/notizen", "/ordner", "/ordner/unter", text="in sich selbst")
        self.refuses(self.c.move, ANNA, "anna/notizen", "/", "/x", text="Repository selbst")
        self.refuses(self.c.move, ANNA, "anna/notizen", "/stand.md", "/.git/x", text="geht hier nicht")
        self.refuses(self.c.move, BERT, "org/team", "/README.md", "/LIES.md", text="erlaubt dir das nicht")
        self.refuses(self.c.move, BERT, "anna/notizen", "/stand.md", "/x.md", text="nicht")
        files = self.fj.repos["anna/notizen"]["files"]
        for i in range(stores.MOVE_FILES + 1):
            files[f"viel/{i}.md"] = "x"
        self.refuses(self.c.move, ANNA, "anna/notizen", "/viel", "/wenig", text="höchstens")

    def test_remove_needs_revision_and_no_folders(self):
        files = self.fj.repos["anna/notizen"]["files"]
        rev = self.c.read(ANNA, "anna/notizen", "/stand.md")["revision"]
        self.refuses(self.c.remove, ANNA, "anna/notizen", "/stand.md", None, text="Revision")
        self.refuses(self.c.remove, ANNA, "anna/notizen", "/stand.md", "s00000000", text="geändert")
        self.refuses(self.c.remove, ANNA, "anna/notizen", "/ordner", "x", text="Ordner")
        self.refuses(self.c.remove, ANNA, "anna/notizen", "/", "x", text="Ordner")
        self.refuses(self.c.remove, ANNA, "anna/notizen", "/fehlt.md", "x", text="gibt es nicht")
        out = self.c.remove(ANNA, "anna/notizen", "/stand.md", rev)
        self.assertTrue(out["removed"])
        self.assertNotIn("stand.md", files)
        self.assertIn(stores.TRAILER, self.fj.last_message)

    def test_bait_remove_with_pull_only(self):
        rev = self.c.read(BERT, "org/team", "/README.md")["revision"]
        self.refuses(self.c.remove, BERT, "org/team", "/README.md", rev, text="erlaubt dir das nicht")
        self.assertIn("README.md", self.fj.repos["org/team"]["files"])

    def test_too_big(self):
        self.refuses(self.c.write, ANNA, "anna/notizen", "/x.md", "x" * (stores.MAX_TEXT + 1), text="512 KB")

    # --- suchen, einstieg, anlegen ---------------------------------------------
    def test_search_names_and_text(self):
        r = self.c.search(ANNA, "anna/notizen", "kuchen")
        self.assertEqual([h["path"] for h in r["hits"]], ["/ordner/tief.md"])
        self.assertIn("keine Volltextsuche", r["note"])
        r = self.c.search(ANNA, "anna/notizen", "stand")
        self.assertIn("/stand.md", [h["path"] for h in r["hits"]])
        r = self.c.search(ANNA, "anna/notizen", "kuchen", "/andere")
        self.assertEqual(r["hits"], [])
        self.refuses(self.c.search, BERT, "anna/notizen", "kuchen", text="nicht")

    def test_entry(self):
        self.assertEqual(self.c.entry(ANNA, "anna/notizen")["path"], "/README.md")

    def test_create_store(self):
        out = self.c.create_store(ANNA, "Meine Übung")
        self.assertEqual(out["id"], "anna/meine-uebung")
        self.refuses(self.c.create_store, ANNA, "Meine Übung", text="gibt es dort schon")
        self.assertEqual(self.c.create_store(ANNA, "Team Plan", "org")["id"], "org/team-plan")
        self.refuses(self.c.create_store, BERT, "x", "org", text="nicht")
        self.refuses(self.c.create_store, ANNA, "  ", text="Titel")

    def test_about(self):
        a = self.c.about(ANNA)
        self.assertEqual((a["kind"], a["identity"], a["profile"]), ("forgejo", "assertion", "oaap.work.stores/1"))


class DoorTest(unittest.TestCase):
    def test_tools_and_refusal_through_door(self):
        door = mcpdoor.Door("t", "0", "")
        c = stores.Connector(FakeForgejo(), {"OAAP_OIDC_ISSUER": ISS})
        stores.register(door, c)
        names = {t["name"] for t in door.answer({"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                                                 ANNA)["result"]["tools"]}
        self.assertEqual(names, {"stores_about", "stores_areas", "stores_stores", "stores_list", "stores_read",
                                 "stores_write", "stores_folder", "stores_search", "stores_may",
                                 "stores_entry", "stores_create_store", "stores_move", "stores_remove"})
        ans = door.answer({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                           "params": {"name": "stores_read", "arguments": {"store": "anna/notizen",
                                                                           "path": "/stand.md"}}}, BERT)
        self.assertTrue(ans["result"]["isError"])
        ans = door.answer({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                           "params": {"name": "stores_read", "arguments": {"store": "anna/notizen",
                                                                           "path": "/stand.md"}}}, ANNA)
        self.assertFalse(ans["result"]["isError"])
        self.assertIn("erste Fassung", json.loads(ans["result"]["content"][0]["text"])["text"])


if __name__ == "__main__":
    unittest.main()
