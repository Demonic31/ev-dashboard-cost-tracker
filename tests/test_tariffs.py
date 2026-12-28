"""Lecture des tarifs officiels : CSV de la CRE, grilles PDF d'EDF et de TotalEnergies, jours Éclair, cache et pannes."""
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
TE_HEAD = """1 déc. 2026
Option tarifaire Heures Pleines (HP) / Heures Creuses (HC)
Prix du kWh (en €/kWh)
"""
CHARGE = (TE_HEAD + "Heures Pleines Heures Creuses Heures Super Creuses\nHT TTC(1) HT TTC(1) HT TTC(1)\n"
          + "".join(f"{k} kVA 17,43 24,01 0,1612 0,2302 0,1007 0,1576 0,0806 0,1335\n" for k in range(6, 37))
          + "(2) Le tarif du cadran Heures Super Creuses (2h-6h) reste le tarif le moins cher de l’offre.")
ECO = (TE_HEAD + "Heures Pleines Heures Creuses Heures de Vigilance\nOffre Heures Eco+ Offre Heures Eco+\n"
       + "".join(f"{k} kVA 17,43 24,01 0,1341 0,1977 0,0906 0,1455 0,5006 0,6375\n" for k in range(6, 37))
       + "20 jours Eclair comprenant des Heures de Vigilance (de 7h à 10h et de 17h à 20h) pendant lesquelles")
ECLAIR = """<html><script>var x = "2020";</script><h2>Historique des Jours Eclairs par année&nbsp;:</h2>
<ul><li><a href="#">2025</a><div><ul> <li>19 décembre</li> <li>31 d&eacute;cembre</li></ul></div></li>
<li><a href="#">2026</a><div><ul><li>5&nbsp;janvier</li><li>1<sup>er</sup> avril</li><li>22 décembre</li></ul></div></li></ul>
<h2>Heures de Vigilance : qu’est-ce que c’est ?</h2><p>de 7h à 10h</p></html>"""
SURVEY_HEAD = ("date_releve,reseau,puissance_kva,option,fournisseur,offre,type_prix,abonnement_mensuel_ttc_eur,"
               "prix_kwh_base_ttc_eur,prix_kwh_hp_ttc_eur,prix_kwh_hc_ttc_eur\n")
SURVEY = SURVEY_HEAD + "".join(
    f"{day},enedis,{k},base,GAZ DE BORDEAUX,NOVAFIXE ELEC,,23.76,0.19,,\n{day},enedis,{k},hp_hc,GAZ DE BORDEAUX,NOVAFIXE ELEC,,23.763333,,{hp},{hc}\n"
    f"{day},eld,{k},hp_hc,GAZ DE BORDEAUX,NOVAFIXE ELEC,,20,,0.5,0.4\n{day},enedis,{k},hp_hc,AUTRE,X,,,,,\n"
    for day, hp, hc in (("2026-11-06", 0.2054, 0.1528), ("2026-11-20", 0.2054, 0.1528), ("2026-12-04", 0.2089, 0.1552), ("2026-12-27", 0.2089, 0.1552))
    for k in (6, 9, 12))
SHEET = [{"since": "2026-08-01", "bleu": TEMPO_ROW[:2], "blanc": TEMPO_ROW[2:4], "rouge": TEMPO_ROW[4:]}]


def content(url, _max=0):
    """Réponses des sources ; le « PDF » est du texte (pdf_text est remplacé)."""
    if "totalenergies" in url:
        return (ECLAIR if url == T.TE_ECLAIR else CHARGE if "charge" in url else ECO).encode()
    if url == T.SURVEY_FILE:
        return SURVEY.encode()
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

    def test_total(self):
        grid = T.parse_total("te_charge_heures", CHARGE)["te_charge_heures"][0]
        self.assertEqual(grid["since"], "2026-12-01")
        self.assertEqual(list(grid["kva"]), ["6", "9", "12", "15", "18", "24", "30", "36"])
        self.assertEqual(grid["kva"]["12"], {"hp": 0.2302, "hc": 0.1576, "hsc": 0.1335, "subscription": 24.01})
        grid = T.parse_total("te_heures_eco_plus", ECO.replace("1 déc.", "1er juil."))["te_heures_eco_plus"][0]
        self.assertEqual((grid["since"], grid["kva"]["6"]["vigilance"]), ("2026-07-01", 0.6375))

    def test_total_refused(self):
        for old, new, message in (("1 déc. 2026", "Offre", "date introuvable"), ("1 déc.", "31 févr.", "date invalide"), ("1 déc.", "1 ju.", "date introuvable"),
                                  ("Creuses Heures Super", "Super Heures", "colonnes"), ("€/kWh", "€/MWh", "colonnes"), ("(2h-6h)", "(1h-5h)", "horaires"),
                                  ("12 kVA 17,43", "12 kVA -", "illisibles .12 kVA"), ("0,1612 0,2302", "0,2302 0,1612", "HT et TTC"),
                                  ("0,0806 0,1335", "0,1806 0,2335", "incohérents"), ("0,1612 0,2302", "3,1612 4,2302", "aberrante")):
            with self.subTest(new), self.assertRaisesRegex(T.TariffError, message):
                T.parse_total("te_charge_heures", CHARGE.replace(old, new))
        with self.assertRaisesRegex(T.TariffError, "horaires"):
            T.parse_total("te_heures_eco_plus", ECO.replace("7h à 10h", "7h à 15h"))
        with self.assertRaisesRegex(T.TariffError, "colonnes"):
            T.parse_total("te_charge_heures", ECO)

    def test_months(self):
        self.assertEqual([T.month_number(m) for m in ("janv.", "FÉVR.", "mars", "juin", "juil.", "aout", "déc.", "ju", "jui", "x", "lundi")],
                         [1, 2, 3, 6, 7, 8, 12, None, None, None, None])

    def test_eclair(self):
        self.assertEqual(T.parse_eclair(ECLAIR.encode()), {"2025": ["2025-12-19", "2025-12-31"], "2026": ["2026-01-05", "2026-04-01", "2026-12-22"]})
        self.assertEqual(T.parse_eclair(ECLAIR.replace("</ul>\n<h2>", "<li>2027</li></ul><h2>").encode())["2027"], [])

    def test_eclair_refused(self):
        for old, new, message in (("Historique des", "Liste des", "introuvable"), ("Heures de Vigilance", "Fin", "inattendu"), ("22 décembre", "bientôt", "inattendu"),
                                  ("22 décembre", "22 juin", "hors saison"), ("22 décembre", "32 décembre", "invalide"), ("2025<", "Hiver<", "inattendu"),
                                  ("<li>22 décembre</li>", "<li>22 décembre</li>" * 19, "plus de 20")):
            with self.subTest(new), self.assertRaisesRegex(T.TariffError, message):
                T.parse_eclair(ECLAIR.replace(old, new).encode())
        with self.assertRaisesRegex(T.TariffError, "introuvable"):
            T.parse_eclair(b"")
        with self.assertRaisesRegex(T.TariffError, "vide"):
            T.parse_eclair("<p>Historique des jours éclair par année</p><p>2026</p><p>Heures de vigilance</p>".encode())

    def test_survey(self):
        read = T.parse_survey(SURVEY.encode())
        self.assertEqual(read["survey"], "2026-12-27")
        self.assertEqual([(g["since"], g["kva"]["12"]) for g in read["gdb_novafixe"]],
                         [("2026-11-06", {"hc": 0.1528, "hp": 0.2054, "subscription": 23.7633}),
                          ("2026-12-04", {"hc": 0.1552, "hp": 0.2089, "subscription": 23.7633})])

    def test_survey_refused(self):
        for old, new, message in (("puissance_kva", "kva", "colonnes absentes"), ("0.2089", "", "illisible"), ("0.2089", "0.1", "incohérents"), ("0.2089", "9", "aberrante"),
                                  ("2026-12-27,enedis,6,hp_hc,GAZ", "2026-12-28,enedis,6,hp_hc,FAUX", "absente du dernier"), ("NOVAFIXE", "NOVA", "absente du dernier")):
            with self.subTest(new), self.assertRaisesRegex(T.TariffError, message):
                T.parse_survey(SURVEY.replace(old, new).encode())
        with self.assertRaisesRegex(T.TariffError, "colonnes absentes"):
            T.parse_survey(b"")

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
        t.download = lambda url, _max=0: content(url) if url != T.EDF_GRID else \
            ZEN.replace("15 septembre 2026", "1er février 2027").replace("23,59", "24,10").encode()
        t.refresh()
        self.assertEqual(self.tariffs().history("edf_zen_hc", "high", 12),
                         [{"since": "2026-09-15", "price": 0.2359}, {"since": "2027-02-01", "price": 0.241}])
        self.assertEqual(t.current("edf_zen_hc", "2027-01-31")["since"], "2026-09-15")  # pas avant sa date d'effet

    def test_monthly_grid_kept_only_when_prices_change(self):
        t = self.tariffs()
        t.refresh()
        for month, price in (("janv. 2027", "0,2302"), ("févr. 2027", "0,2400")):
            t.download = lambda url, _max=0, m=month, p=price: content(url).replace("déc. 2026".encode(), m.encode()).replace(b"0,2302", p.encode())
            t.refresh()
        self.assertEqual(self.tariffs().history("te_charge_heures", "hp", 12),
                         [{"since": "2026-12-01", "price": 0.2302}, {"since": "2027-02-01", "price": 0.24}])
        self.assertEqual(t.history("te_charge_heures", "hp", 3), [])

    def test_survey_credit(self):
        t = self.tariffs()
        self.assertEqual({s["credit"] for s in t.sources()}, {""})
        t.refresh()
        credits = {s["key"]: s["credit"] for s in self.tariffs().sources() if s["credit"]}  # relu du cache
        self.assertEqual(list(credits), ["gdb_novafixe"])
        self.assertRegex(credits["gdb_novafixe"], "Médiateur national de l'énergie .energie-info.fr., relevé du 27/12/2026")
        self.assertEqual([p["price"] for p in t.history("gdb_novafixe", "hc", 12)], [0.1528, 0.1552])

    def test_eclair_calendar(self):
        t = self.tariffs()
        self.assertEqual(t.calendar("te_eclair"), {})
        t.refresh()
        t.status["te_eclair"]["fetched_at"] = "2026-12-24T08:00:00+01:00"
        t.save()
        days = self.tariffs().calendar("te_eclair")
        self.assertEqual([d for d, kind in days.items() if kind == "eclair"], ["2025-12-19", "2025-12-31", "2026-01-05", "2026-04-01", "2026-12-22"])
        self.assertEqual((days["2026-01-06"], days["2026-12-21"], max(days)), ("normal", "normal", "2026-12-22"))
        self.assertFalse({"2025-12-18", "2026-04-16", "2026-10-14", "2026-12-23"} & set(days))  # avant la liste, hors saison, trop récent
        t.status["te_eclair"]["fetched_at"] = "2027-01-20T08:00:00+01:00"
        self.assertEqual(max(t.calendar("te_eclair")), "2027-01-13")
        # une année retirée de la page est gardée, une année corrigée est remplacée
        t.download = lambda url, _max=0: content(url).replace(b"2025</a>", b"2027</a>").replace("19 décembre".encode(), b"4 janvier").replace("31 d&eacute;cembre".encode(), b"5 janvier")
        t.refresh()
        self.assertEqual({y: len(d) for y, d in t.calendars["te_eclair"].items()}, {"2025": 2, "2026": 3, "2027": 2})

    def test_eclair_page_changed(self):
        t = self.tariffs()
        t.refresh()
        t.download = lambda url, _max=0: content(url).replace(b"Historique", b"Archives")
        self.assertFalse(t.refresh())
        offer = {"name": "Heures Eco+", "calendar": {"source": "te_eclair"}}
        self.assertRegex(t.alerts(SHEET, [offer], 12)[0], "jours Éclair.*derniers jours connus conservés")
        self.assertEqual(t.alerts(SHEET, [], 12), [])  # offre masquée : pas d'alerte
        self.assertIn("2026-12-22", t.calendar("te_eclair"))

    def test_failures_keep_last_prices(self):
        t = self.tariffs()
        t.refresh()

        def down(url, _max=0):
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
        t.download = lambda url, _max=0: content(url).replace(b"PART_VARIABLE_TTC", b"PRIX")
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
