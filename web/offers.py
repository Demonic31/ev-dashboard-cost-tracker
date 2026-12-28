"""Offres d'électricité du comparatif, décrites dans tariffs/<fournisseur>/offers.json (format : tariffs/README.md).

Le fichier donne les règles de chaque offre ; les prix viennent du .env. Le calcul est fait par la page
(static/offers.js) : ici, lecture, vérification et ajout des prix. Une description invalide arrête le démarrage avec
un message clair, plutôt que de fausser un coût.
"""
import glob
import json
import os
import re

OFFER_KEYS = {"id", "name", "color", "cost", "prices", "hours", "calendar", "rules", "parts", "detail", "method", "subscription"}
RULE_KEYS = {"months", "days", "hours", "calendar", "price", "part"}
CALENDAR_KEYS = {"source", "type", "from", "to", "weekdays_only", "guess_tempo", "label"}
DAY_KINDS = {"weekend", "holiday"}
CALENDARS = {"zen_flex"}  # calendriers fournis par le serveur
METER = "meter"  # heures creuses du compteur (onglet Paramètres du Sheet)


def env_price(name, env=os.environ):
    value = env.get(name, "").strip().replace(",", ".")
    return float(value) if value else None


def _check(ok, message):
    if not ok:
        raise ValueError(message)


def _check_texts(offer):
    allowed = {f"price.{k}" for k in offer["prices"]} | {f"hours.{k}" for k in (*offer.get("hours", {}), METER)}
    for key, text in [("detail", t) for t in offer["detail"]] + [("method", offer.get("method", ""))]:
        extra = {"split"} | ({"calendar"} if "calendar" in offer else set()) if key == "detail" else set()
        for name in re.findall(r"\{([^}]*)\}", text):
            _check(name in allowed | extra, f"« {{{name}}} » inconnu dans « {key} »")


def _check_rules(offer):
    hours = offer.get("hours", {})
    _check(METER not in hours, f"« {METER} » est un nom réservé")
    for name, ranges in hours.items():
        _check(ranges and all(len(r) == 2 and all(0 <= h <= 24 for h in r) for r in ranges), f"plage « {name} » invalide")
    rules = offer["rules"]
    _check(rules, "aucune règle")
    for rule in rules:
        _check(set(rule) <= RULE_KEYS, f"clé inconnue dans une règle : {', '.join(sorted(set(rule) - RULE_KEYS))}")
        _check(rule.get("price") in offer["prices"], f"prix « {rule.get('price')} » inconnu dans une règle")
        _check(rule.get("hours", METER) in {METER, *hours}, f"plage « {rule.get('hours')} » inconnue dans une règle")
        _check(set(rule.get("days", [])) <= DAY_KINDS, f"jours acceptés : {', '.join(sorted(DAY_KINDS))}")
        _check("months" not in rule or (len(rule["months"]) == 2 and all(m in range(1, 13) for m in rule["months"])),
               "« months » attend deux mois, de 1 à 12")
        _check("calendar" not in rule or (rule["calendar"] is True and "calendar" in offer),
               "règle « calendar » sans calendrier")
    _check(set(rules[-1]) <= {"price", "part"}, "la dernière règle doit être sans condition")
    _check("parts" not in offer or set(offer["parts"]) == {r["part"] for r in rules if "part" in r},
           "« parts » ne reprend pas les parts des règles")


def _check_offer(offer):
    _check(set(offer) <= OFFER_KEYS, f"clé inconnue : {', '.join(sorted(set(offer) - OFFER_KEYS))}")
    needed = {"id", "name", "color"} | (set() if offer.get("cost") == "sheet" else {"prices", "rules", "detail"})
    _check(needed <= set(offer), f"clé manquante : {', '.join(sorted(needed - set(offer)))}")
    if offer.get("cost") == "sheet":
        return
    _check("cost" not in offer, "« cost » n'accepte que « sheet »")
    if "calendar" in offer:
        calendar = offer["calendar"]
        _check(set(calendar) <= CALENDAR_KEYS, "clé inconnue dans « calendar »")
        _check({"source", "type", "label"} <= set(calendar), "« calendar » attend source, type et label")
        _check(calendar["source"] in CALENDARS, f"calendrier « {calendar['source']} » inconnu")
        _check(("from" in calendar) == ("to" in calendar), "« calendar » : from et to vont ensemble")
    _check_rules(offer)
    _check_texts(offer)


def _prices(offer, env):
    """Prix de chaque tranche, [{since, price}] du plus ancien au plus récent ; celui du .env prend le pas."""
    out, names = {}, []
    for key, spec in offer["prices"].items():
        _check(set(spec) <= {"env", "history"} and spec, f"prix « {key} » : env et / ou history")
        history = sorted(spec.get("history", []), key=lambda p: p["since"])
        _check(all(isinstance(p["price"], (int, float)) and p["price"] > 0 for p in history), f"prix « {key} » : history invalide")
        forced = env_price(spec["env"], env) if "env" in spec else None
        out[key] = [{"since": None, "price": forced}] if forced else history
        names.append(spec.get("env", key))
    return out, [] if all(out.values()) else names


def load_offers(tariffs_dir, env=os.environ):
    """Offres à afficher, prix compris. OFFERS (identifiants séparés par des virgules) les limite ; vide = toutes.

    L'offre dont le coût vient du Sheet (Tempo) est la référence du comparatif : toujours affichée, en tête.
    Une offre à laquelle il manque un prix garde la liste de ses variables dans « missing »."""
    offers = []
    for path in sorted(glob.glob(os.path.join(tariffs_dir, "*", "offers.json"))):
        with open(path, encoding="utf-8") as f:
            content = json.load(f)
        for offer in content["offers"]:
            try:
                _check_offer(offer)
                _check(offer["id"] not in {o["id"] for o in offers}, "identifiant déjà utilisé")
                offer = dict(offer, provider=content["provider"])
                if "prices" in offer:
                    offer["prices"], offer["missing"] = _prices(offer, env)
            except (ValueError, KeyError, TypeError) as exc:
                raise ValueError(f"{path}, offre « {offer.get('id', '?')} » : {exc}") from exc
            offers.append(offer)
    _check(sum(o.get("cost") == "sheet" for o in offers) == 1,
           f"{tariffs_dir} : une offre, et une seule, doit avoir « cost: sheet » (référence du comparatif)")
    wanted = [w.strip() for w in env.get("OFFERS", "").split(",") if w.strip()]
    known = [o["id"] for o in offers]
    unknown = [w for w in wanted if w not in known]
    _check(not unknown, f"OFFERS : offre inconnue « {', '.join(unknown)} » (offres possibles : {', '.join(known)})")
    offers = [o for o in offers if not wanted or o["id"] in wanted or o.get("cost") == "sheet"]
    return sorted(offers, key=lambda o: o.get("cost") != "sheet")
