"""Lecture des tarifs officiels : CSV de la CRE, grille PDF d'EDF, cache et pannes."""
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from unittest import mock

import requests

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web"))
import tariffs as T  # noqa: E402  pylint: disable=wrong-import-position

BASE = ("DATE_DEBUT;DATE_FIN;P_SOUSCRITE;PART_FIXE_HT;PART_FIXE_TTC;PART_VARIABLE_HT;PART_VARIABLE_TTC\r\n"
        "01/02/2026;31/07/2026;6;;;;\r\n"
        "01/02/2026;31/07/2026;12;212,88;286,86;0,1297;0,1927\r\n"
        "01/08/2026;;6;143,28;190,81;0,1361;0,2001\r\n"
        "01/08/2026;;9;178,8;239,84;0,1348;0,1985\r\n"
        "01/08/2026;;12;212,88;286,86;0,1348;0,1985\r\n")
HPHC = ("DATE_DEBUT;DATE_FIN;P_SOUSCRITE;PART_FIXE_TTC;PART_VARIABLE_HC_TTC;PART_VARIABLE_HP_TTC\n"
        + "".join(f"01/08/2026;;{k};200;0,1589;0,2142\n" for k in (6, 9, 12)))
TEMPO_ROW = (0.1356, 0.1654, 0.1536, 0.1921, 0.1615, 0.7295)
TEMPO = ("DATE_DEBUT;P_SOUSCRITE;PART_FIXE_TTC;" + ";".join(c for _, c in T.TEMPO_SLOTS) + "\n"
         + "".join(f"01/08/2026;{k};200;" + ";".join(str(p).replace(".", ",") for p in TEMPO_ROW) + "\n" for k in (6, 9, 12)))
ZEN = """« Zen Week-End »
Applicable à compter du 15 septembre 2026 pour toute nouvelle souscription.
Option Week-End (TTC)
Puissance
souscrite (kVA) Abonnement mensuel (€/mois) Prix du kWh
(cts €/kWh)
Heures Semaine Heures Week-
End
6 15,86 22,85 17,10
Option Heures Creuses + WE (TTC)
Puissance souscrite (kVA) Abonnement mensuel (€/mois) Prix du kWh
(cts €/kWh)
Heures Pleines Semaine Heures Creuses Semaine Heures Pleines Week-End Heures Creuses Week-End
6 15,86 23,59 17,62 17,62 17,62
9 19,88 23,59 17,62 17,62 17,62
12 23,76 23,59 17,62 17,62 17,62

Option Flex (TTC)
Puissance souscrite (kVA) Abonnement mensuel (€/mois) Prix du kWh
(cts €/kWh)
Heures Creuses
Jour Éco Heures Pleines Jour Éco Heures Creuses Jour Sobriété Heures Pleines Jour Sobriété
6 15,86 15,95 21,42 21,42 74,67
9 19,88 15,95 21,42 21,42 74,67
12 23,76 15,95 21,42 21,42 74,67

Majoration pour les auto-producteurs individuels avec injection (€/an HT) : 9,84
"""
SHEET = [{"since": "2026-08-01", "bleu": TEMPO_ROW[:2], "blanc": TEMPO_ROW[2:4], "rouge": TEMPO_ROW[4:]}]


def content(url):
    """Réponses des sources ; le « PDF » est du texte (pdf_text est remplacé)."""
    return (ZEN if url == T.EDF_GRID else BASE if "c13d" in url else HPHC if "f730" in url else TEMPO).encode()


class Parsing(unittest.TestCase):
    base = staticmethod(lambda text: T.parse_cre(text.encode(), [("all", "PART_VARIABLE_TTC")]))

    def test_cre(self):
        grids = {g["since"]: g["kva"] for g in self.base("\ufeff" + BASE)}
        self.assertEqual(grids["2026-08-01"]["6"], {"all": 0.2001, "subscription": 15.9})
        self.assertEqual(grids["2026-08-01"]["12"], {"all": 0.1985, "subscription": 23.91})
        self.assertEqual(list(grids["2026-02-01"]), ["12"])  # ligne sans prix ignorée

    def test_cre_refused(self):
        for text, message in ((BASE.replace("VARIABLE_TTC", "VAR_TTC"), "colonnes absentes"), ("<html>Erreur</html>", "colonnes absentes"),
                              ("", "colonnes absentes"), (BASE.split("\r\n")[0], "aucun tarif"),
                              (BASE.replace("0,1985", "19,85"), "aberrante"), (BASE.replace("0,2001", "abc"), "illisible"),
                              (BASE.replace(";;9;", ";;10;"), "absentes")):
            with self.subTest(message), self.assertRaisesRegex(T.TariffError, message):
                self.base(text)
        with self.assertRaisesRegex(T.TariffError, "incohérents"):
            T.parse_cre(HPHC.replace("0,1589", "0,3").encode(), [("hc", "PART_VARIABLE_HC_TTC"), ("hp", "PART_VARIABLE_HP_TTC")], [("hc", "hp")])

    def test_edf(self):
        grids = T.parse_edf(ZEN)
        self.assertEqual(grids["edf_zen_hc"][0]["since"], "2026-09-15")
        self.assertEqual(grids["edf_zen_hc"][0]["kva"]["12"], {"high": 0.2359, "low": 0.1762, "subscription": 23.76})
        self.assertEqual(grids["edf_zen_flex"][0]["kva"]["9"],
                         {"eco_hc": 0.1595, "eco_hp": 0.2142, "sob_hc": 0.2142, "sob_hp": 0.7467, "subscription": 19.88})
        self.assertEqual(T.parse_edf(ZEN.replace("15 septembre", "1er février"))["edf_zen_hc"][0]["since"], "2026-02-01")

    def test_edf_refused(self):
        for old, new, message in (("Applicable", "Valable", "date d'effet introuvable"), ("15 septembre", "31 février", "invalide"),
                                  ("Option Flex", "Option Souple", "introuvable"),
                                  ("Heures Pleines Semaine Heures Creuses Semaine", "Heures Creuses Semaine Heures Pleines Semaine", "modifiées"),
                                  ("(cts €/kWh)", "(€/MWh)", "modifiées"), ("17,62 17,62 17,62", "17,62 18,62 17,62", "même prix"),
                                  ("9 19,88 15,95 21,42 21,42 74,67", "9 19,88 15,95 21,42 74,67", "illisibles"),
                                  ("21,42 74,67", "21,42 0,74", "aberrante")):
            with self.subTest(message), self.assertRaisesRegex(T.TariffError, message):
                T.parse_edf(ZEN.replace(old, new))

    def test_broken_pdf(self):
        try:
            import pypdf  # noqa: F401  pylint: disable=import-outside-toplevel,unused-import
        except ImportError:
            self.skipTest("pypdf absent")
        for data in (b"", b"<html></html>", b"%PDF-1.7\n1 0 obj\n<<"):
            with self.subTest(data), self.assertRaises(T.TariffError):
                T.pdf_text(data)

    def test_subscribed_power(self):
        self.assertEqual([T.subscribed_kva({"SUBSCRIBED_KVA": v}) for v in ("9", "12", " 12 kVA ", "")], [9, 12, 12, 6])
        for value in ("10", "12,5", "abc"):
            with self.assertRaisesRegex(ValueError, "puissance inconnue"):
                T.subscribed_kva({"SUBSCRIBED_KVA": value})


@mock.patch.object(T, "pdf_text", lambda data: data.decode())
class Refresh(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        logging_off = mock.patch.object(T.log, "disabled", True)
        logging_off.start()
        self.addCleanup(logging_off.stop)

    def tariffs(self, download=content):
        t = T.Tariffs(self.dir, start=False)
        t.download = download
        return t

    def test_read_cache_and_powers(self):
        self.assertTrue(self.tariffs().refresh())
        cached = self.tariffs()  # redémarrage : tout vient du cache
        self.assertEqual(cached.history("cre_base", "all", 12),
                         [{"since": "2026-02-01", "price": 0.1927}, {"since": "2026-08-01", "price": 0.1985}])
        self.assertEqual(cached.history("cre_base", "all", 9), [{"since": "2026-08-01", "price": 0.1985}])
        self.assertEqual(cached.history("edf_zen_hc", "low", 12), [{"since": "2026-09-15", "price": 0.1762}])
        self.assertEqual(cached.history("edf_zen_hc", "low", 3), [])
        self.assertTrue(all(s["fetched_at"] for s in cached.sources()))

    def test_new_zen_grid_is_added_to_history(self):
        t = self.tariffs()
        t.refresh()
        t.download = lambda url: content(url) if url != T.EDF_GRID else \
            ZEN.replace("15 septembre 2026", "1er février 2027").replace("23,59", "24,10").encode()
        t.refresh()
        self.assertEqual(self.tariffs().history("edf_zen_hc", "high", 12),
                         [{"since": "2026-09-15", "price": 0.2359}, {"since": "2027-02-01", "price": 0.241}])
        self.assertEqual(t.current("edf_zen_hc", "2027-01-31")["since"], "2026-09-15")  # pas avant sa date d'effet

    def test_failures_keep_last_prices(self):
        t = self.tariffs()
        t.refresh()

        def down(url):
            raise requests.ConnectionError("adresse interne")
        t.download = down
        self.assertFalse(t.refresh())
        self.assertEqual(t.history("cre_base", "all", 12)[-1]["price"], 0.1985)
        offers = [{"name": "Base", "price_specs": {"all": {"source": "cre_base.all", "forced": None}}}]
        self.assertEqual(t.alerts(SHEET, offers, 12), [])  # panne récente : rien à signaler
        for state in t.status.values():
            state["fetched_at"] = (datetime.now().astimezone() - timedelta(days=4)).isoformat()
        alerts = t.alerts(SHEET, offers, 12)
        self.assertEqual(len(alerts), 2)  # Base et Tempo ; pas les offres non affichées
        self.assertNotIn("interne", "".join(alerts))

    def test_format_change_is_reported_at_once(self):
        t = self.tariffs()
        t.refresh()
        t.download = lambda url: content(url).replace(b"PART_VARIABLE_TTC", b"PRIX")
        self.assertFalse(t.refresh())
        offers = [{"name": "Base", "price_specs": {"all": {"source": "cre_base.all", "forced": None}}}]
        self.assertRegex(t.alerts(SHEET, offers, 12)[0], "colonnes absentes.*derniers prix connus conservés")
        self.assertEqual(t.history("cre_base", "all", 12)[-1]["price"], 0.1985)

    def test_tempo_alerts(self):
        t = self.tariffs()
        t.refresh()
        self.assertEqual(t.alerts(SHEET, [], 12), [])
        self.assertRegex(t.alerts([dict(SHEET[0], since="2026-02-01")], [], 12)[0], "Nouveau tarif Tempo du 01/08/2026 absent")
        self.assertRegex(t.alerts([dict(SHEET[0], bleu=[0.1, 0.1654])], [], 12)[0], "ne correspond pas")

    def test_unreadable_cache(self):
        for text in ("{", "[]", json.dumps({"grids": {"cre_base": [1]}, "fetched_at": {}})):
            with open(os.path.join(self.dir, "tariffs.json"), "w", encoding="utf-8") as f:
                f.write(text)
            self.assertFalse(self.tariffs().known("cre_base"))


if __name__ == "__main__":
    unittest.main()
