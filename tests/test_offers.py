"""Lecture et vérification des offres d'électricité (tariffs/) et ajout des prix du .env."""
import copy
import json
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "web"))
from offers import default_ids, load_offers, price_offers  # noqa: E402  pylint: disable=wrong-import-position
from tariffs import Tariffs  # noqa: E402  pylint: disable=wrong-import-position

TARIFFS = os.path.join(ROOT, "tariffs")
TEMPO = {"id": "ref", "name": "Réf", "color": "--accent", "cost": "sheet"}
OFFER = {"id": "test", "name": "Test", "color": "--base",
         "prices": {"hc": {"env": "T_HC"}, "hp": {"env": "T_HP"}}, "hours": {"nuit": [[22, 6]]},
         "rules": [{"hours": "nuit", "price": "hc"}, {"price": "hp"}], "detail": ["{price.hc} {hours.nuit}"]}


class Offers(unittest.TestCase):
    def load(self, *offers, env=None):
        with tempfile.TemporaryDirectory() as tmp:
            os.mkdir(os.path.join(tmp, "x"))
            with open(os.path.join(tmp, "x", "offers.json"), "w", encoding="utf-8") as f:
                json.dump({"provider": "X", "offers": [*offers, TEMPO]}, f)
            return load_offers(tmp, env or {})

    def refused(self, message, **changes):
        offer = {k: v for k, v in dict(copy.deepcopy(OFFER), **changes).items() if v is not None}
        with self.assertRaisesRegex(ValueError, message):
            self.load(offer)

    def official(self):
        tariffs = Tariffs("", start=False)
        tariffs.grids["cre_base"] = {
            "2026-02-01": {"since": "2026-02-01", "kva": {"6": {"all": 0.1940}, "12": {"all": 0.1927}}},
            "2026-08-01": {"since": "2026-08-01", "kva": {"6": {"all": 0.2001}, "12": {"all": 0.1985}}}}
        return tariffs

    def priced(self, kva, env=None):
        return {o["id"]: o for o in price_offers(load_offers(TARIFFS, env or {}), self.official(), kva)}

    def test_provided_files(self):
        offers = load_offers(TARIFFS, {})
        self.assertEqual([o["id"] for o in offers], ["tempo", "base", "heures-creuses", "zen-week-end", "zen-flex", "gdb-novafixe",
                                                    "octopus-go", "octosaisons", "te-charge-heures", "te-heures-eco-plus"])
        for offer in offers[1:]:
            self.assertTrue(all(("history" if offer["provider"] == "Octopus Energy" else "source") in s for s in offer["price_specs"].values()), offer["id"])
            self.assertEqual(all("env" in s for s in offer["price_specs"].values()), offer["provider"] == "EDF", offer["id"])

    def test_official_prices_follow_subscribed_power(self):
        self.assertEqual(self.priced(12)["base"]["prices"]["all"],
                         [{"since": "2026-02-01", "price": 0.1927}, {"since": "2026-08-01", "price": 0.1985}])
        self.assertEqual(self.priced(6)["base"]["prices"]["all"][-1]["price"], 0.2001)

    def test_env_price_wins_and_reports_the_gap(self):
        base = self.priced(12, {"BASE_PRICE_KWH": "0,1985"})["base"]
        self.assertEqual((base["prices"]["all"], base["outdated"]), ([{"since": None, "price": 0.1985}], []))
        base = self.priced(6, {"BASE_PRICE_KWH": "0.1985"})["base"]
        self.assertEqual(base["outdated"], ["BASE_PRICE_KWH = 0,1985 au lieu de 0,2001"])

    def test_missing_prices(self):
        self.assertEqual(self.priced(12)["zen-flex"]["missing"], "tarif officiel pas encore lu")
        self.assertEqual(self.priced(36)["base"]["missing"], "offre non proposée en 36 kVA")
        test = price_offers(self.load(OFFER, env={"T_HC": "0.1"}), self.official(), 12)[1]
        self.assertEqual(test["missing"], "Renseigner T_HC / T_HP dans .env")

    def test_selection(self):
        offers = load_offers(TARIFFS, {})
        self.assertEqual(default_ids(offers, {"OFFERS": "zen-flex, base"}), ["base", "zen-flex"])
        self.assertEqual(default_ids(offers, {}), ["base", "heures-creuses", "zen-week-end", "zen-flex", "gdb-novafixe", "octopus-go", "octosaisons",
                                                   "te-charge-heures", "te-heures-eco-plus"])
        with self.assertRaisesRegex(ValueError, "inconnue « zen »"):
            default_ids(offers, {"OFFERS": "zen"})

    def test_reference_first(self):
        self.assertEqual([o["id"] for o in self.load(OFFER)], ["ref", "test"])

    def test_env_price_overrides_history(self):
        history = [{"since": "2026-08-01", "price": 0.3}, {"since": "2026-02-01", "price": 0.2}]
        offer = dict(OFFER, prices={"hc": {"env": "T_HC", "history": history}, "hp": {"history": history}})
        prices = price_offers(self.load(offer, env={"T_HC": "0.1"}), self.official(), 12)[1]["prices"]
        self.assertEqual(prices["hc"], [{"since": None, "price": 0.1}])
        self.assertEqual([p["since"] for p in prices["hp"]], ["2026-02-01", "2026-08-01"])

    def test_invalid_descriptions(self):
        self.refused("clé inconnue : couleur", couleur="x")
        self.refused("clé manquante : detail", detail=None)
        self.refused("sans condition", rules=[{"hours": "nuit", "price": "hc"}])
        self.refused("prix « x » inconnu", rules=[{"price": "x"}])
        self.refused("plage « jour » inconnue", rules=[{"hours": "jour", "price": "hc"}, {"price": "hp"}])
        self.refused("jours acceptés", rules=[{"days": ["lundi"], "price": "hc"}, {"price": "hp"}])
        self.refused("deux mois", rules=[{"months": [0, 3], "price": "hc"}, {"price": "hp"}])
        self.refused("sans calendrier", rules=[{"calendar": True, "price": "hc"}, {"price": "hp"}])
        self.refused("« {price.x} » inconnu", detail=["{price.x}"])
        self.refused("invalide", hours={"nuit": [[22, 30]]})
        self.refused("source « cre_base.hc » inconnue", prices={"hc": {"source": "cre_base.hc"}, "hp": {"env": "T_HP"}})
        self.refused("calendrier « autre » inconnu", calendar={"source": "autre", "type": "a", "label": "b"})

    def test_duplicate_and_missing_reference(self):
        with self.assertRaisesRegex(ValueError, "déjà utilisé"):
            self.load(OFFER, OFFER)
        with tempfile.TemporaryDirectory() as tmp, self.assertRaisesRegex(ValueError, "une seule"):
            load_offers(tmp, {})


if __name__ == "__main__":
    unittest.main()
