"""Die Einrichtungstür (RFC-0131) gegen ein nachgebautes Forgejo (ohne Netz).

    py -3 -m unittest test_setup      (im Ordner apps/forgejo/oaap)
"""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import setup_door  # noqa: E402


class FakeAdmin:
    """Nur was der Admin-Weg braucht, so wie am 05.12.2026 an ws375-git gemessen."""

    def __init__(self, scopes_admin=True):
        self.users = {"anna": {"login": "anna", "login_name": "sub-anna", "source_id": 1},
                      "lokal": {"login": "lokal", "login_name": "", "source_id": 0},
                      "zu": {"login": "zu", "login_name": "sub-zu", "source_id": 1,
                             "prohibit_login": True}}
        self.orgs = {"pxx": {"username": "pxx", "full_name": "PXX", "visibility": "private",
                             "owners": ["bert"]}}
        self.scopes_admin = scopes_admin
        self.calls = []

    def request(self, method, path, body=None, sudo=None):
        self.calls.append((method, path, body, sudo))
        assert sudo is None, "die Einrichtungstür handelt nie als Person"
        p = path.split("?")[0]
        parts = p.strip("/").split("/")
        if method == "GET" and parts[0] == "users" and len(parts) == 2:
            u = self.users.get(parts[1])
            return (200, dict(u), {}) if u else (404, {"message": "user redirect does not exist"}, {})
        if method == "GET" and parts[:2] == ["admin", "orgs"]:
            return 200, [{k: v for k, v in o.items() if k != "owners"} for o in self.orgs.values()], {}
        if method == "GET" and parts[0] == "orgs" and len(parts) == 2:
            o = self.orgs.get(parts[1])
            return (200, {k: v for k, v in o.items() if k != "owners"}, {}) if o else (404, {}, {})
        if method == "GET" and parts[0] == "orgs" and parts[2:] == ["teams"]:
            o = self.orgs.get(parts[1])
            return (200, [{"id": parts[1], "name": "Owners"}], {}) if o else (404, {}, {})
        if method == "GET" and parts[0] == "teams" and parts[2:] == ["members"]:
            return 200, [{"login": x} for x in self.orgs[parts[1]]["owners"]], {}
        if method == "POST" and parts[:2] == ["admin", "users"] and parts[3:] == ["orgs"]:
            if not self.scopes_admin:
                return 403, {"message": "token does not have at least one of required scope(s): [write:admin]"}, {}
            if parts[2] not in self.users:
                return 404, {}, {}
            if body["username"] in self.orgs:
                return 422, {"message": "user already exists"}, {}
            self.orgs[body["username"]] = {"username": body["username"], "full_name": body["full_name"],
                                           "visibility": body["visibility"],
                                           "description": body["description"], "owners": [parts[2]]}
            return 201, dict(self.orgs[body["username"]]), {}
        return 404, {}, {}


def post(fj, items, dry=False, remove=False, actor="ta"):
    body = json.dumps({"v": 1, ("remove" if remove else "items"): items, "dry": dry}).encode()
    code, doc = setup_door.post(fj, body, actor)
    return code, doc["results"]


class SetupDoorTest(unittest.TestCase):
    def test_key(self):
        env = {"OAAP_SETUP_KEY": "k1"}
        self.assertTrue(setup_door.authorized({"Authorization": "Bearer k1"}, env))
        self.assertFalse(setup_door.authorized({"Authorization": "Bearer k2"}, env))
        self.assertFalse(setup_door.authorized({}, env))
        self.assertFalse(setup_door.authorized({"Authorization": "Bearer "}, {}))

    def test_kinds_and_list(self):
        fj = FakeAdmin()
        self.assertEqual(setup_door.get(fj, "", "")[1]["kinds"], ["area", "repo"])
        code, doc = setup_door.get(fj, "area", "")
        self.assertEqual(code, 200)
        self.assertEqual(doc["items"], [{"id": "pxx", "title": "PXX", "visibility": "private",
                                         "owners": ["bert"]}])
        self.assertEqual(setup_door.get(fj, "area", "pxx")[1]["state"], "present")
        self.assertEqual(setup_door.get(fj, "area", "pxx-neu")[1]["state"], "absent")
        self.assertEqual(setup_door.get(fj, "role", "")[0], 400)

    def test_make_private_for_owner(self):
        fj = FakeAdmin()
        _, res = post(fj, [{"kind": "area", "id": "pxx-vertrieb", "title": "Vertrieb", "owner": "anna"}],
                      actor="pxx-ta")
        self.assertEqual(res[0]["result"], "made", res)
        o = fj.orgs["pxx-vertrieb"]
        self.assertEqual(o["visibility"], "private")
        self.assertEqual(o["owners"], ["anna"])
        self.assertIn("von pxx-ta für anna", o["description"])
        posts = [c for c in fj.calls if c[0] == "POST"]
        self.assertEqual(posts[0][1], "/admin/users/anna/orgs")

    def test_present_is_not_changed(self):
        fj = FakeAdmin()
        _, res = post(fj, [{"kind": "area", "id": "pxx", "owner": "anna"}])
        self.assertEqual(res[0]["result"], "present")
        self.assertIn("bert", res[0]["note"])
        self.assertEqual(fj.orgs["pxx"]["owners"], ["bert"])
        self.assertFalse([c for c in fj.calls if c[0] == "POST"])

    def test_refusals(self):
        fj = FakeAdmin()
        cases = [({"kind": "area", "id": "pxx-x", "owner": "niemand"}, "einmal"),
                 ({"kind": "area", "id": "pxx-x", "owner": "lokal"}, "lokales Konto"),
                 ({"kind": "area", "id": "pxx-x", "owner": "zu"}, "gesperrt"),
                 ({"kind": "area", "id": "PXX X", "owner": "anna"}, "Name der Organisation"),
                 ({"kind": "area", "id": "-pxx", "owner": "anna"}, "Name der Organisation"),
                 ({"kind": "area", "id": "a" * 41, "owner": "anna"}, "Name der Organisation"),
                 ({"kind": "area", "id": "pxx-x"}, "owner"),
                 ({"kind": "area", "id": "pxx-x", "owner": "anna", "visibility": "public"}, "visibility"),
                 ({"kind": "area", "id": "pxx-x", "owner": "anna", "token": "x"}, "Geheimnisse"),
                 ({"kind": "area", "id": "pxx-x", "owner": "anna", "members": ["b"]}, "unbekannte Felder"),
                 ({"kind": "role", "id": "pxx-x", "owner": "anna"}, "unbekannte Art")]
        for it, word in cases:
            _, res = post(fj, [it])
            self.assertEqual(res[0]["result"], "refused", it)
            self.assertIn(word, res[0]["note"], it)
        self.assertNotIn("pxx-x", fj.orgs)
        self.assertFalse([c for c in fj.calls if c[0] == "POST"])

    def test_dry_run_writes_nothing(self):
        fj = FakeAdmin()
        _, res = post(fj, [{"kind": "area", "id": "pxx-a", "owner": "anna"}], dry=True)
        self.assertEqual(res[0]["result"], "would_make")
        self.assertNotIn("pxx-a", fj.orgs)

    def test_remove_is_refused(self):
        fj = FakeAdmin()
        _, res = post(fj, [{"kind": "area", "id": "pxx"}], remove=True)
        self.assertEqual(res[0]["result"], "refused")
        self.assertIn("pxx", fj.orgs)

    def test_missing_scope_says_restart(self):
        fj = FakeAdmin(scopes_admin=False)
        _, res = post(fj, [{"kind": "area", "id": "pxx-b", "owner": "anna"}])
        self.assertEqual(res[0]["result"], "refused")
        self.assertIn("write:admin", res[0]["note"])

    def test_scope_403_names_the_right(self):
        fj = FakeAdmin()
        real = fj.request
        fj.request = lambda m, p, b=None, sudo=None: (403, {}, {}) if p.startswith("/orgs/") else real(m, p, b, sudo)
        _, res = post(fj, [{"kind": "area", "id": "pxx-c", "owner": "anna"}])
        self.assertEqual(res[0]["result"], "refused")
        self.assertIn("read:organization", res[0]["note"])

    def test_scopes_cover_what_the_door_calls(self):
        import ast
        src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "app.py"), encoding="utf-8").read()
        scopes = next(ast.literal_eval(n.value) for n in ast.parse(src).body
                      if isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") == "SCOPES")
        # GET /orgs/{o} und /teams/{id}/members: read:organization; POST /admin/users/{u}/orgs:
        # write:admin; /admin/orgs, /users/{u} mit login_name: read:admin (gemessen 05.12.2026)
        self.assertTrue({"write:admin", "read:organization", "read:admin"} <= set(scopes))
        # +oaap.5: POST /orgs/{o}/repos (Art repo) verlangt write:organization (F13, 08.12.2026);
        # Deploy-Schlüssel /repos/{o}/{r}/keys: write:repository
        self.assertTrue({"write:organization", "write:repository"} <= set(scopes))

    def test_malformed(self):
        fj = FakeAdmin()
        for body in (b"x", b"{}", json.dumps({"v": 1, "items": [], "remove": []}).encode(),
                     json.dumps({"v": 1, "items": ["x"]}).encode(),
                     json.dumps({"v": 1, "items": [], "dry": "ja"}).encode()):
            with self.assertRaises(setup_door.Malformed):
                setup_door.post(fj, body, "ta")



W = "ssh-ed25519 " + "A" * 68 + " oaap-node-red https://halle-test.inv1.example"
R = "ssh-ed25519 " + "B" * 68 + " oaap-node-red https://halle.inv1.example"


class FakeRepos(FakeAdmin):
    """Repositories und Deploy-Schlüssel, wie Forgejo 15 sie über die API führt."""

    def __init__(self):
        super().__init__()
        self.orgs["inv1"] = {"username": "inv1", "full_name": "inv1", "visibility": "private",
                             "owners": ["anna"]}
        self.repos, self.keys, self.next = {}, {}, 1

    def request(self, method, path, body=None, sudo=None):
        p = path.split("?")[0]
        parts = p.strip("/").split("/")
        if parts[0] == "repos":
            self.calls.append((method, path, body, sudo))
            assert sudo is None
            full = "/".join(parts[1:3])
            if method == "GET" and len(parts) == 3:
                return (200, dict(self.repos[full]), {}) if full in self.repos else (404, {}, {})
            if parts[3:4] == ["keys"]:
                if full not in self.repos:
                    return 404, {}, {}
                ks = self.keys.setdefault(full, [])
                if method == "GET":
                    return 200, [dict(k) for k in ks], {}
                if method == "POST":
                    k = dict(body, id=self.next, fingerprint="SHA256:%d" % self.next)
                    self.next += 1
                    ks.append(k)
                    return 201, dict(k), {}
                if method == "DELETE":
                    self.keys[full] = [k for k in ks if str(k["id"]) != parts[4]]
                    return 204, None, {}
        if method == "POST" and parts[0] == "orgs" and parts[2:] == ["repos"]:
            self.calls.append((method, path, body, sudo))
            full = parts[1] + "/" + body["name"]
            if full in self.repos:
                return 409, {"message": "repository already exists"}, {}
            self.repos[full] = {"full_name": full, "private": body["private"]}
            return 201, dict(self.repos[full]), {}
        return super().request(method, path, body, sudo)


class RepoKindTest(unittest.TestCase):
    def test_make_with_writer_and_reader_then_present(self):
        fj = FakeRepos()
        code, res = post(fj, [{"kind": "repo", "id": "inv1/halle", "writer": W, "reader": R}])
        self.assertEqual(res[0]["result"], "made", res)
        self.assertTrue(fj.repos["inv1/halle"]["private"])
        ks = {k["title"]: k for k in fj.keys["inv1/halle"]}
        self.assertEqual(ks["oaap-writer"]["read_only"], False)
        self.assertEqual(ks["oaap-reader"]["read_only"], True)
        self.assertNotIn("oaap-node-red", ks["oaap-writer"]["key"])  # ohne Kommentar
        _, res = post(fj, [{"kind": "repo", "id": "inv1/halle", "writer": W, "reader": R}])
        self.assertEqual(res[0]["result"], "present")
        doc = setup_door.get(fj, "repo", "inv1/halle")[1]
        self.assertEqual(doc["ssh_path"], "inv1/halle.git")
        self.assertEqual(sorted(k["title"] for k in doc["keys"]), ["oaap-reader", "oaap-writer"])
        self.assertNotIn("key", doc["keys"][0])

    def test_writer_first_reader_later_and_replace(self):
        fj = FakeRepos()
        self.assertEqual(post(fj, [{"kind": "repo", "id": "inv1/halle", "writer": W}])[1][0]["result"], "made")
        self.assertEqual(len(fj.keys["inv1/halle"]), 1)
        self.assertEqual(post(fj, [{"kind": "repo", "id": "inv1/halle", "writer": W, "reader": R}])[1][0]["result"], "made")
        R2 = "ssh-ed25519 " + "C" * 68
        _, res = post(fj, [{"kind": "repo", "id": "inv1/halle", "writer": W, "reader": R2}])
        self.assertIn("oaap-reader ersetzt", res[0]["note"])
        readers = [k for k in fj.keys["inv1/halle"] if k["title"] == "oaap-reader"]
        self.assertEqual(len(readers), 1)
        self.assertTrue(readers[0]["key"].startswith("ssh-ed25519 CCC"))

    def test_foreign_deploy_keys_stay(self):
        fj = FakeRepos()
        post(fj, [{"kind": "repo", "id": "inv1/halle", "writer": W}])
        fj.keys["inv1/halle"].append({"id": 99, "title": "jemand", "key": "ssh-ed25519 " + "D" * 68, "read_only": True})
        post(fj, [{"kind": "repo", "id": "inv1/halle", "writer": "ssh-ed25519 " + "E" * 68}])
        self.assertIn("jemand", [k["title"] for k in fj.keys["inv1/halle"]])

    def test_dry_and_refusals(self):
        fj = FakeRepos()
        self.assertEqual(post(fj, [{"kind": "repo", "id": "inv1/halle", "writer": W}], dry=True)[1][0]["result"], "would_make")
        self.assertEqual(fj.repos, {})
        cases = [({"kind": "repo", "id": "fremd/halle", "writer": W}, "Organisation"),
                 ({"kind": "repo", "id": "inv1", "writer": W}, "organisation"),
                 ({"kind": "repo", "id": "inv1/halle", "writer": "ssh-ed25519 kurz"}, "öffentlicher"),
                 ({"kind": "repo", "id": "inv1/halle", "writer": W, "reader": W}, "verschiedene"),
                 ({"kind": "repo", "id": "inv1/halle", "writer": W, "key": "x"}, "Geheimnisse"),
                 ({"kind": "repo", "id": "inv1/halle", "writer": W, "owner": "anna"}, "unbekannte Felder")]
        for it, word in cases:
            res = post(fj, [it])[1][0]
            self.assertEqual(res["result"], "refused", it)
            self.assertIn(word, res["note"], it)
        self.assertEqual(post(fj, [{"kind": "repo", "id": "inv1/halle"}], remove=True)[1][0]["result"], "refused")
        self.assertEqual(setup_door.get(fj, "repo", "")[0], 400)
        self.assertEqual(setup_door.get(fj, "repo", "inv1/neu")[1]["state"], "absent")

if __name__ == "__main__":
    unittest.main()
