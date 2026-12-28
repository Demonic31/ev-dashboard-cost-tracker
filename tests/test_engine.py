"""Calculs : valeurs attendues calculées à la main (grille d'août 2026, pertes 1,15)."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from core import engine, tempo  # noqa: E402  pylint: disable=wrong-import-position

LOSS = 1.15


def charge(start, kwh=10, slots=None, cid=None, end=None, mileage=None, manual=False):
    return {"id": cid or "C-" + start, "start_at": start, "end_at": end, "start_level": 20, "end_level": 40,
            "kwh": kwh, "mileage": mileage, "slots": slots or [0] * 6, "source": "psacc", "manual": manual}


def trip(start, end, distance=10, kwh=1.5, mileage=None, manual=False, tid=None):
    return {"id": tid or ("M-" if manual else "T-") + start, "start_at": start, "end_at": end, "distance": distance,
            "kwh": kwh, "kwh_100": None, "mileage": mileage, "manual": manual}


def row(result, index=0):
    return dict(zip(result["charges"]["headers"], result["charges"]["rows"][index]))


def cost(item, colors=None):
    return sum(engine.slot_costs(item, colors or {}, LOSS))


class TempoTest(unittest.TestCase):
    def test_dates(self):
        self.assertEqual(tempo.iso_utc(tempo.parse_utc("2026-10-01T22:00:00.900+02:00")), "2026-10-01T20:00:00Z")
        with self.assertRaises(ValueError):
            tempo.parse_utc("2026-10-01T22:00:00")

    def test_hours(self):
        # 22 h et 6 h à Paris (heure d'été)
        self.assertTrue(tempo.is_hc(tempo.parse_utc("2026-10-01T20:00:00Z")))
        self.assertFalse(tempo.is_hc(tempo.parse_utc("2026-10-01T19:59:59Z")))
        self.assertFalse(tempo.is_hc(tempo.parse_utc("2026-10-02T04:00:00Z")))
        self.assertEqual(tempo.tempo_day(tempo.parse_utc("2026-10-02T03:59:59Z")), "2026-10-01")
        self.assertEqual(tempo.tempo_day(tempo.parse_utc("2026-10-02T04:00:00Z")), "2026-10-02")


class SlotCostTest(unittest.TestCase):
    def test_slots(self):
        start = "2026-10-01T20:00:00Z"
        self.assertAlmostEqual(cost(charge(start, slots=[10, 0, 0, 0, 0, 0])), 1.5594, places=9)
        self.assertAlmostEqual(cost(charge(start, kwh=20.7, slots=[12.706, 7.994, 0, 0, 0, 0])), 3.50191238, places=9)
        self.assertAlmostEqual(cost(charge(start, kwh=5, slots=[0, 0, 0, 0, 0, 5])), 4.194625, places=9)

    def test_without_slots(self):
        colors = {"2026-12-01": "BLANC", "2026-12-02": "ROUGE"}
        # 23 h à Paris un jour BLANC : 10 x 0,1536 x 1,15
        self.assertAlmostEqual(cost(charge("2026-12-01T22:00:00Z"), colors), 1.7664, places=9)
        # 5 h le 2 : jour Tempo du 1er (BLANC), et non la couleur du 2
        self.assertAlmostEqual(cost(charge("2026-12-02T04:00:00Z"), colors), 1.7664, places=9)
        # couleur inconnue : BLEU HC, 10 x 0,1356 x 1,15
        self.assertAlmostEqual(cost(charge("2026-12-01T22:00:00Z")), 1.5594, places=9)
        # 12 h le 1er, jour BLANC : HP, 10 x 0,1921 x 1,15
        self.assertAlmostEqual(cost(charge("2026-12-01T11:00:00Z"), colors), 2.20915, places=9)

    def test_missing_kwh_costs_nothing(self):
        result = engine.compute([charge("2026-12-01T22:00:00Z", kwh=None)], [], {}, LOSS)
        self.assertEqual(row(result)["Coût (€)"], 0)
        self.assertEqual(row(result)["kWh facturés (compteur)"], "")
        self.assertEqual(row(result)["€/kWh"], "")

    def test_price_change(self):
        # 31 janvier 23 h : grille d'août 2025, 10 x 0,1232 x 1,15
        self.assertAlmostEqual(cost(charge("2026-01-31T22:00:00Z")), 1.4168, places=9)
        # 1er février 3 h : grille de février (date civile), couleur du 31 janvier (BLANC) : 10 x 0,1499 x 1,15
        self.assertAlmostEqual(cost(charge("2026-02-01T02:00:00Z"), {"2026-01-31": "BLANC", "2026-02-01": "ROUGE"}),
                               1.72385, places=9)

    def test_before_first_grid(self):
        old = charge("2025-07-01T20:00:00Z")
        self.assertIsNone(engine.slot_costs(old, {}, LOSS))
        result = engine.compute([old], [], {}, LOSS)
        self.assertEqual(row(result)["Coût (€)"], "")
        self.assertEqual(row(result)["€/kWh"], "")
        self.assertEqual(result["slot_costs"], {})


class MileageTest(unittest.TestCase):
    CHARGE = "2026-10-05T20:00:00Z"

    def km(self, trips, mileage=1100):
        return row(engine.compute([charge(self.CHARGE, mileage=mileage)], trips, {}, LOSS))["Km depuis charge préc."]

    def test_first_from_previous_day(self):
        trips = [trip("2026-10-03T08:00:00Z", "2026-10-03T09:00:00Z", mileage=1000),
                 trip("2026-10-04T08:00:00Z", "2026-10-04T09:00:00Z", mileage=1040),
                 trip("2026-10-05T08:00:00Z", "2026-10-05T09:00:00Z", mileage=1070)]
        self.assertEqual(self.km(trips), 60)

    def test_first_from_same_day(self):
        trips = [trip("2026-10-05T08:00:00Z", "2026-10-05T09:00:00Z", distance=20, mileage=1050),
                 trip("2026-10-05T12:00:00Z", "2026-10-05T13:00:00Z", distance=30, mileage=1090)]
        self.assertEqual(self.km(trips), 70)  # 1100 - (1050 - 20)

    def test_first_without_reference(self):
        self.assertEqual(self.km([]), "")
        self.assertEqual(self.km([trip("2026-10-03T08:00:00Z", "2026-10-03T09:00:00Z", mileage=1000)], None), "")

    def test_following_rows(self):
        charges = [charge("2026-10-01T20:00:00Z", mileage=1000), charge("2026-10-02T20:00:00Z"),
                   charge("2026-10-03T20:00:00Z", mileage=1200), charge("2026-10-04T20:00:00Z", mileage=1150)]
        result = engine.compute(list(reversed(charges)), [], {}, LOSS)
        self.assertEqual([row(result, i)["Km depuis charge préc."] for i in range(4)], ["", "", "", -50])
        self.assertEqual(row(result, 3)["€/100 km"], "")


class AggregateTest(unittest.TestCase):
    def setUp(self):
        charges = [
            charge("2026-09-30T20:00:00Z", slots=[10, 0, 0, 0, 0, 0], mileage=1000),  # 1,5594 €
            charge("2026-10-02T20:00:00Z", kwh=5, slots=[0, 0, 0, 0, 0, 5], mileage=1100),  # 4,194625 €
            charge("2026-10-04T20:00:00Z", kwh=20.7, slots=[12.706, 7.994, 0, 0, 0, 0], mileage=1300),
        ]
        trips = [trip("2026-10-01T08:00:00Z", "2026-10-01T09:00:00Z", distance=40, kwh=6),
                 trip("2026-10-03T08:00:00Z", "2026-10-03T09:00:00Z", distance=60, kwh=9),
                 trip("2026-10-03T12:00:00Z", "2026-10-03T13:00:00Z", distance=100, kwh=None, manual=True)]
        self.result = engine.compute(charges, trips, {"2026-10-02": "ROUGE", "2026-09-30": "BLEU"}, LOSS)

    def test_kpi(self):
        values = [k["value"] for k in self.result["kpi"]]
        # coût 1,5594 + 4,194625 + 3,50191238 ; kWh (10 + 5 + 20,7) x 1,15 ; km 100 + 200
        expected = [9.25593738, 41.055, 300, 2.56551246, 29.555 / 3, 9.25593738 / 41.055, 3, 200, 15]
        for value, wanted in zip(values, expected):
            self.assertAlmostEqual(value, wanted, places=8)
        self.assertEqual(len(values), 9)

    def test_months(self):
        september, october = self.result["months"]
        self.assertEqual((september["month"], september["charges"], september["km"], september["eur_100km"]),
                         ("2026-09", 1, 0, ""))
        self.assertAlmostEqual(september["kwh"], 11.5)
        self.assertEqual((october["month"], october["charges"], october["km"]), ("2026-10", 2, 300))
        self.assertAlmostEqual(october["cost"], 7.69653738, places=9)
        self.assertAlmostEqual(october["kwh"], 29.555)
        self.assertAlmostEqual(october["eur_100km"], 2.56551246, places=8)

    def test_tranches(self):
        tranches = self.result["tranches"]
        for tranche, wanted in zip(tranches, [26.1119, 9.1931, 0, 0, 0, 5.75]):
            self.assertAlmostEqual(tranche["kwh"], wanted, places=9)
        self.assertEqual(tranches[5]["tranche"], "Rouge HP")
        self.assertAlmostEqual(tranches[5]["part"], 5.75 / 41.055)

    def test_row_and_shape(self):
        second = row(self.result, 1)
        self.assertEqual(second["Début"], "2026-10-02T22:00:00")
        self.assertEqual(second["Couleur Tempo (début)"], "ROUGE")
        self.assertEqual(second["Fin"], "")
        self.assertEqual(second["Durée (h)"], "")
        self.assertAlmostEqual(second["€/100 km"], 4.194625)
        self.assertEqual(len(self.result["charges"]["headers"]), 23)
        self.assertEqual(len(self.result["trips"]["headers"]), 8)
        self.assertEqual([c["day"] for c in self.result["colors"]], ["2026-09-30", "2026-10-02"])
        self.assertEqual(self.result["tempo_prices"][-1],
                         {"since": "2026-08-01", "bleu": [0.1356, 0.1654], "blanc": [0.1536, 0.1921],
                          "rouge": [0.1615, 0.7295]})

    def test_empty(self):
        result = engine.compute([], [], {}, LOSS)
        self.assertEqual([k["value"] for k in result["kpi"]], [0, 0, 0, "", "", "", 0, 0, ""])
        self.assertEqual(result["months"], [])
        self.assertEqual({t["part"] for t in result["tranches"]}, {""})


class TripTest(unittest.TestCase):
    def test_overlap_and_touching(self):
        manual = trip("2026-10-01T08:00:00Z", "2026-10-01T09:00:00Z", manual=True, tid="M-1")
        overlapping = trip("2026-10-01T08:59:00Z", "2026-10-01T09:30:00Z", tid="T-1")
        after = trip("2026-10-01T09:00:00Z", "2026-10-01T09:30:00Z", tid="T-2")
        before = trip("2026-10-01T07:00:00Z", "2026-10-01T08:00:00Z", tid="T-3")
        kept = engine.effective_trips([manual, overlapping, after, before])
        self.assertEqual([t["id"] for t in kept], ["M-1", "T-2", "T-3"])


class DaylightSavingTest(unittest.TestCase):
    def test_autumn(self):
        # 25 octobre 2026 : 23 h (UTC+2) -> 5 h (UTC+1) = 7 h réelles
        result = engine.compute([charge("2026-10-24T21:00:00Z", end="2026-10-25T04:00:00Z")], [], {}, LOSS)
        first = row(result)
        self.assertEqual((first["Début"], first["Fin"]), ("2026-10-24T23:00:00", "2026-10-25T05:00:00"))
        self.assertEqual(first["Durée (h)"], 7)
        self.assertEqual(tempo.tempo_day(tempo.parse_utc("2026-10-25T04:00:00Z")), "2026-10-24")  # 5 h
        self.assertEqual(tempo.tempo_day(tempo.parse_utc("2026-10-25T05:00:00Z")), "2026-10-25")  # 6 h

    def test_spring(self):
        # 28 mars 2027 : 23 h (UTC+1) -> 5 h (UTC+2) = 5 h réelles
        result = engine.compute([charge("2027-03-27T22:00:00Z", end="2027-03-28T03:00:00Z")], [], {}, LOSS)
        self.assertEqual(row(result)["Fin"], "2027-03-28T05:00:00")
        self.assertEqual(row(result)["Durée (h)"], 5)
        self.assertEqual(tempo.tempo_day(tempo.parse_utc("2027-03-28T03:59:00Z")), "2027-03-27")  # 5 h 59
        self.assertEqual(tempo.tempo_day(tempo.parse_utc("2027-03-28T04:00:00Z")), "2027-03-28")  # 6 h


if __name__ == "__main__":
    unittest.main()
