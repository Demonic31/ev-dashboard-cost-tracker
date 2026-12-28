"""Préférences d'affichage : fichier settings.json, cascade et point d'API en écriture."""
import http.client
import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "web"))
from settings import Settings  # noqa: E402  pylint: disable=wrong-import-position
try:
    from dashboard_server import PasswordGate, hash_password, make_handler  # pylint: disable=wrong-import-position
except ModuleNotFoundError:  # dépendances du dashboard absentes (google-auth…) : seul le stockage est testé
    make_handler = None

CHOICES = {"offers": ["base", "hc", "flex"], "fuels": ["sp98", "gazole"]}
DEFAULTS = {"offers": ["base", "hc"], "fuels": ["sp98", "gazole"]}
ENV = dict(DEFAULTS, period="")
CHOSEN = {"offers": ["flex"], "fuels": [], "period": "season"}


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.file = os.path.join(self.dir, "settings.json")

    def settings(self, choices=None, defaults=None):
        return Settings(self.dir, choices or CHOICES, defaults or DEFAULTS)

    def write(self, text):
        with open(self.file, "w", encoding="utf-8") as f:
            f.write(text)

    def stored(self):
        with open(self.file, encoding="utf-8") as f:
            return json.load(f)


class Store(Base):
    def test_defaults_without_file(self):
        self.assertEqual(self.settings().get(), ENV)

    def test_saved_then_read_again(self):
        self.settings().save(CHOSEN)
        self.assertEqual(self.settings().get(), CHOSEN)

    def test_reset(self):
        settings = self.settings()
        settings.save(CHOSEN)
        settings.reset()
        self.assertEqual((settings.get(), self.settings().get()), (ENV, ENV))

    def test_only_differences_are_kept(self):
        self.settings().save(dict(ENV, period="month"))
        self.assertEqual(self.stored()["global"], {"period": "month"})
        # le .env change ensuite : les réglages jamais touchés le suivent
        self.assertEqual(self.settings(defaults=dict(DEFAULTS, offers=["hc"])).get()["offers"], ["hc"])

    def test_display_order(self):
        settings = self.settings()
        settings.save(dict(ENV, offers=["flex", "base", "flex"]))
        self.assertEqual(settings.get()["offers"], ["base", "flex"])

    def test_choices_removed_since(self):
        self.settings().save(dict(ENV, offers=["base", "flex"], fuels=["gazole"]))
        settings = self.settings({"offers": ["base"], "fuels": ["sp98"]}, {"offers": ["base"], "fuels": ["sp98"]})
        self.assertEqual(settings.get(), {"offers": ["base"], "fuels": ["sp98"], "period": ""})

    def test_damaged_file(self):
        for text in ("{", "[]", "null"):
            self.write(text)
            with self.subTest(text), self.assertLogs("ev-dashboard", "WARNING"):
                self.assertEqual(self.settings().get(), ENV)

    def test_invalid_stored_values(self):
        for text in ('{"global": 3, "vehicles": []}', '{"global": {"offers": "base", "fuels": 1, "period": []}}'):
            self.write(text)
            with self.subTest(text):
                settings = self.settings()
                self.assertEqual(settings.get(), ENV)
                settings.save(CHOSEN)
                self.assertEqual(self.settings().get(), CHOSEN)

    def test_vehicle_then_global_then_env(self):
        self.write(json.dumps({"global": {"period": "year", "fuels": []}, "vehicles": {"v1": {"period": "month"}}}))
        settings = self.settings()
        self.assertEqual(settings.get("v1"), {"offers": ["base", "hc"], "fuels": [], "period": "month"})
        self.assertEqual(settings.get("v2")["period"], "year")
        settings.save(CHOSEN)
        self.assertEqual(self.stored()["vehicles"], {"v1": {"period": "month"}})

    def test_refused_values(self):
        settings = self.settings()
        for values in (None, [], {}, {"offers": []}, dict(CHOSEN, more=1), dict(CHOSEN, offers="base"), dict(CHOSEN, offers=[1]),
                       dict(CHOSEN, offers=["tempo"]), dict(CHOSEN, fuels=["e10"]), dict(CHOSEN, period="custom"), dict(CHOSEN, period=[])):
            with self.subTest(values), self.assertRaises(ValueError):
                settings.save(values)
        self.assertFalse(os.path.exists(self.file))

    def test_no_data_dir(self):
        settings = Settings("", CHOICES, DEFAULTS)
        with self.assertRaises(OSError):
            settings.save(CHOSEN)
        self.assertEqual(settings.get(), ENV)


@unittest.skipUnless(make_handler, "dépendances du dashboard absentes")
class Api(Base):
    def serve(self, scope="proxy", password=False):
        self.config = self.settings()
        self.gate = PasswordGate(hash_password("mot de passe de test", n=2 ** 4) if password else "", "0" * 64 if password else "",
                                 "", scope)
        handler = make_handler(*[None] * 9, self.gate, *[None] * 4, self.config)
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.port = server.server_address[1]

    def post(self, body, **headers):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        self.addCleanup(conn.close)
        conn.request("POST", "/api/settings", body if isinstance(body, str) else json.dumps(body),
                     {"Content-Type": "application/json", **{k.replace("_", "-"): v for k, v in headers.items()}})
        resp = conn.getresponse()
        return resp.status, json.loads(resp.read())

    def test_save_and_reset(self):
        self.serve()
        self.assertEqual(self.post(CHOSEN, Origin=f"http://127.0.0.1:{self.port}"), (200, CHOSEN))
        self.assertEqual(self.config.get(), CHOSEN)
        self.assertEqual(self.post({"reset": True}, Sec_Fetch_Site="same-origin"), (200, ENV))

    def test_refused_requests(self):
        self.serve()
        for status, body, headers in ((400, "{", {}), (400, "null", {}), (400, "[" * 4000, {}), (400, dict(CHOSEN, period="x"), {}),
                                      (413, " " * 5000, {}), (403, CHOSEN, {"Content_Type": "text/plain"}),
                                      (403, CHOSEN, {"Origin": "https://autre.example"}), (403, CHOSEN, {"Origin": "null"}),
                                      (403, CHOSEN, {"Sec_Fetch_Site": "cross-site"}), (403, CHOSEN, {"Sec_Fetch_Site": "same-site"})):
            with self.subTest(status=status, headers=headers):
                self.assertEqual(self.post(body, **headers)[0], status)
        self.assertEqual(self.config.get(), ENV)

    def test_login_required(self):
        self.serve(scope="all", password=True)
        self.assertEqual(self.post(CHOSEN)[0], 401)
        self.assertEqual(self.post(CHOSEN, Cookie=f"{self.gate.COOKIE}=9999999999.faux")[0], 401)
        self.assertEqual(self.config.get(), ENV)
        cookie = self.gate.cookie(False, False).split(";")[0]
        self.assertEqual(self.post(CHOSEN, Cookie=cookie)[0], 200)

    def test_internet_without_password(self):
        self.serve()
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        self.addCleanup(conn.close)
        conn.request("POST", "/api/settings", json.dumps(CHOSEN), {"Content-Type": "application/json", "X-Forwarded-For": "203.0.113.5"})
        self.assertEqual(conn.getresponse().status, 403)
        self.assertEqual(self.config.get(), ENV)


if __name__ == "__main__":
    unittest.main()
