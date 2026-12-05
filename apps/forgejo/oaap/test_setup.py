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
        self.assertEqual(setup_door.get(fj, "", "")[1]["kinds"], ["area"])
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

    def test_malformed(self):
        fj = FakeAdmin()
        for body in (b"x", b"{}", json.dumps({"v": 1, "items": [], "remove": []}).encode(),
                     json.dumps({"v": 1, "items": ["x"]}).encode(),
                     json.dumps({"v": 1, "items": [], "dry": "ja"}).encode()):
            with self.assertRaises(setup_door.Malformed):
                setup_door.post(fj, body, "ta")


if __name__ == "__main__":
    unittest.main()
