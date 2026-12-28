"""Conversion des lignes du Sheet et comparaison avec les calculs."""
import os
import sys
import unittest
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from core import engine, sheet  # noqa: E402  pylint: disable=wrong-import-position


def serial(text):
    return (datetime.fromisoformat(text) - datetime(1899, 12, 30)).total_seconds() / 86400


def raw_from_computed(computed):
    """Plages brutes d'un Sheet qui afficherait exactement ces valeurs."""
    def table(data):
        return [data["headers"]] + [[serial(v) if i in (1, 2) and v else v for i, v in enumerate(r)]
                                    for r in data["rows"]]

    charges = table(computed["charges"])
    for row in charges[1:]:
        row[15] = (row[2] - row[1]) * 24 if row[2] else ""  # comme le Sheet : (C - B) * 24, en heure murale

    return {
        "kpi": [[k["label"] for k in computed["kpi"]], [k["value"] for k in computed["kpi"]]],
        "months": [["Mois", "Recharges", "kWh", "Coût (€)", "Km", "€/100 km"]]
        + [[m["month"], m["charges"], m["kwh"], m["cost"], m["km"], m["eur_100km"]] for m in computed["months"]],
        "tranches": [["Tranche", "kWh compteur", "Part"]]
        + [[t["tranche"], t["kwh"], t["part"]] for t in computed["tranches"]],
        "charges": charges,
        "trips": table(computed["trips"]),
        "colors": [["Jour", "Couleur"]] + [[serial(c["day"]), c["color"]] for c in computed["colors"]],
        "settings": [[v] for v in computed["hc_hours"] + [computed["loss_coef"]]],
        "tempo_grid": [[serial(p["since"]), *p["bleu"], *p["blanc"], *p["rouge"]] for p in computed["tempo_prices"]],
    }


def sample():
    charges = [{"id": "C-1", "start_at": "2026-10-24T21:00:00Z", "end_at": "2026-10-25T04:00:00Z",
                "start_level": 20, "end_level": 40, "kwh": 10, "mileage": 1000, "slots": [10, 0, 0, 0, 0, 0],
                "source": "psacc", "manual": False}]
    trips = [{"id": "T-1", "start_at": "2026-10-24T08:00:00Z", "end_at": "2026-10-24T09:00:00Z", "distance": 40,
              "kwh": 6, "kwh_100": 15, "mileage": 990, "manual": False}]
    return engine.compute(charges, trips, {"2026-10-24": "BLEU"}, 1.15)


class ConversionTest(unittest.TestCase):
    def test_dates(self):
        value = serial("2026-10-01T22:00:00")
        self.assertEqual(sheet.serial_to_utc(value + 0.4 / 86400), "2026-10-01T20:00:00Z")
        self.assertEqual(sheet.serial_to_utc(value - 0.4 / 86400), "2026-10-01T20:00:00Z")
        self.assertEqual(sheet.serial_to_day(value), "2026-10-01")
        self.assertIsNone(sheet.serial_to_utc("2026-10-01"))
        self.assertIsNone(sheet.serial_to_day(""))

    def test_rows(self):
        start = serial("2026-10-01T22:00:00")
        self.assertEqual(sheet.charge_from_row(["M-1", start, "", "", 80, "12", 1000]), {
            "id": "M-1", "start_at": "2026-10-01T20:00:00Z", "end_at": None, "start_level": None, "end_level": 80,
            "kwh": None, "mileage": 1000, "slots": [0] * 6, "source": None, "manual": True})
        self.assertEqual(sheet.trip_from_row(["T-1", start]), {
            "id": "T-1", "start_at": "2026-10-01T20:00:00Z", "end_at": None, "distance": None, "kwh": None,
            "kwh_100": None, "mileage": None, "manual": False})
        for row in ([], ["C-1"], ["", start], ["C-1", "hier"]):
            self.assertIsNone(sheet.charge_from_row(row))
        self.assertFalse(sheet.is_manual("C-1"))
        self.assertTrue(sheet.is_manual("M-1"))

    def test_colors(self):
        rows = [[serial("2026-10-01"), "BLEU"], [serial("2026-10-01"), "ROUGE"], ["", "BLANC"], [46000]]
        self.assertEqual(sheet.colors_from_rows(rows), {"2026-10-01": "BLEU"})


class CompareTest(unittest.TestCase):
    def setUp(self):
        self.computed = sample()
        self.raw = raw_from_computed(self.computed)

    def gaps(self):
        return sheet.compare(self.raw, self.computed)

    def assert_gap(self, *parts):
        gaps = self.gaps()
        self.assertTrue(any(all(p in g for p in parts) for g in gaps), gaps)

    def test_no_gap(self):
        self.assertEqual(self.gaps(), [])

    def test_blank_slots_and_wall_duration(self):
        row = self.raw["charges"][1]
        row[8:13] = [""] * 5
        row[15] = 6  # heure murale : 23 h -> 5 h, alors que la durée réelle est de 7 h
        self.assertEqual(self.computed["charges"]["rows"][0][15], 7)
        self.assertEqual(self.gaps(), [])

    def test_blank_month_sum(self):
        charge = {"id": "C-1", "start_at": "2026-10-01T20:00:00Z", "end_at": None, "start_level": 20,
                  "end_level": 40, "kwh": 10, "mileage": None, "slots": [10, 0, 0, 0, 0, 0], "source": "psacc",
                  "manual": False}
        self.computed = engine.compute([charge], [], {}, 1.15)
        self.raw = raw_from_computed(self.computed)
        self.raw["months"][1][4] = ""  # QUERY : somme vide quand aucun km n'est connu
        self.assertEqual(self.gaps(), [])

    def test_cost(self):
        self.raw["charges"][1][18] = 1.56
        self.assertEqual(self.gaps(), ["Recharge C-1 · Coût (€) : Sheet 1.56, SQLite 1.5594"])

    def test_kpi(self):
        self.raw["kpi"][1][0] = 2
        self.assert_gap("Coût total (€)", "Sheet 2,")

    def test_date(self):
        end = self.raw["charges"][1][2]
        self.raw["charges"][1][2] = end + 43 / 86400  # sous le seuil de réécriture de la synchro
        self.assertEqual(self.gaps(), [])
        self.raw["charges"][1][2] = end + 60 / 86400
        self.assert_gap("C-1 · Fin", "05:01:00")

    def test_missing_on_each_side(self):
        self.raw["trips"].pop()
        self.assert_gap("Trajet T-1", "absent du Sheet")
        self.raw["charges"].append(["C-2", serial("2026-10-26T22:00:00")])
        self.assert_gap("Recharge C-2", "absent du calcul SQLite")

    def test_duplicate_and_missing_id(self):
        self.raw["charges"] += [self.raw["charges"][1], ["", serial("2026-10-26T22:00:00")]]
        self.assert_gap("Recharge C-1", "double")
        self.assert_gap("sans ID")

    def test_color(self):
        self.raw["colors"][1][1] = "ROUGE"
        self.assert_gap("Couleur du 2026-10-24", "Sheet ROUGE, SQLite BLEU")

    def test_price(self):
        self.raw["tempo_grid"][2][1] = 0.14
        self.assert_gap("Grille du 2026-08-01", "Bleu HC")

    def test_coefficient(self):
        self.raw["settings"][2] = [1.2]
        self.assert_gap("Coefficient pertes")

    def test_error_cell(self):
        self.raw["charges"][1][18] = "#N/A"
        self.assert_gap("Coût (€)", "#N/A")
        self.raw["months"] = [["#REF!"]]
        self.assert_gap("Par mois", "#REF!")
        self.assert_gap("Mois 2026-10", "absent du Sheet")


if __name__ == "__main__":
    unittest.main()
