"""Lecture et vérification des offres d'électricité (tariffs/) et ajout des prix du .env."""
import copy
import json
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "web"))
from offers import load_offers  # noqa: E402  pylint: disable=wrong-import-position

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

    def test_edf_file(self):
        offers = load_offers(TARIFFS, {"BASE_PRICE_KWH": "0,1985", "ZEN_LOW_PRICE_KWH": "0.1"})
        self.assertEqual([o["id"] for o in offers], ["tempo", "base", "heures-creuses", "zen-week-end", "zen-flex"])
        by_id = {o["id"]: o for o in offers}
        self.assertEqual(by_id["base"]["prices"], {"all": [{"since": None, "price": 0.1985}]})
        self.assertEqual(by_id["base"]["missing"], [])
        self.assertEqual(by_id["zen-week-end"]["missing"], ["ZEN_LOW_PRICE_KWH", "ZEN_HIGH_PRICE_KWH"])

    def test_example_env_prices_every_offer(self):
        with open(os.path.join(ROOT, ".env.example"), encoding="utf-8") as f:
            env = dict(line.strip().split("=", 1) for line in f if "=" in line and not line.startswith("#"))
        self.assertFalse([o["id"] for o in load_offers(TARIFFS, env) if o.get("missing")])

    def test_selection(self):
        ids = [o["id"] for o in load_offers(TARIFFS, {"OFFERS": "zen-flex, base"})]
        self.assertEqual(ids, ["tempo", "base", "zen-flex"])
        with self.assertRaisesRegex(ValueError, "inconnue « zen »"):
            load_offers(TARIFFS, {"OFFERS": "zen"})

    def test_reference_first(self):
        self.assertEqual([o["id"] for o in self.load(OFFER)], ["ref", "test"])

    def test_env_price_overrides_history(self):
        history = [{"since": "2026-08-01", "price": 0.3}, {"since": "2026-02-01", "price": 0.2}]
        offer = dict(OFFER, prices={"hc": {"env": "T_HC", "history": history}, "hp": {"history": history}})
        prices = self.load(offer, env={"T_HC": "0.1"})[1]["prices"]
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
        self.refused("calendrier « autre » inconnu", calendar={"source": "autre", "type": "a", "label": "b"})

    def test_duplicate_and_missing_reference(self):
        with self.assertRaisesRegex(ValueError, "déjà utilisé"):
            self.load(OFFER, OFFER)
        with tempfile.TemporaryDirectory() as tmp, self.assertRaisesRegex(ValueError, "une seule"):
            load_offers(tmp, {})


if __name__ == "__main__":
    unittest.main()
