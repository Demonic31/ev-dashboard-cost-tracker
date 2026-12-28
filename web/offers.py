"""Offres d'électricité du comparatif, décrites dans tariffs/<fournisseur>/offers.json (format : tariffs/README.md).

Le fichier donne les règles de chaque offre ; les prix viennent des tarifs officiels (tariffs.py) ou du .env, qui
prend le pas. Le calcul est fait par la page (static/offers.js) : ici, lecture, vérification et ajout des prix. Une description invalide arrête le démarrage avec
un message clair, plutôt que de fausser un coût.
"""
import glob
import json
import os
import re

from tariffs import SLOTS

OFFER_KEYS = {"id", "name", "color", "cost", "prices", "hours", "calendar", "rules", "parts", "detail", "method", "subscription"}
RULE_KEYS = {"months", "days", "hours", "calendar", "price", "part"}
CALENDAR_KEYS = {"source", "type", "from", "to", "weekdays_only", "guess_tempo", "label"}
DAY_KINDS = {"weekend", "holiday"}
CALENDARS = {"zen_flex", "te_eclair", "tempo"}  # calendriers fournis par le serveur (tempo : couleurs du Sheet)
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


def _price_specs(offer, env):
    """Origine du prix de chaque tranche : {env, source, history, forced (prix du .env)}."""
    out = {}
    for key, spec in offer["prices"].items():
        _check(set(spec) <= {"env", "source", "history"} and spec, f"prix « {key} » : env, source ou history")
        history = sorted(spec.get("history", []), key=lambda p: p["since"])
        _check(all(isinstance(p["price"], (int, float)) and p["price"] > 0 for p in history), f"prix « {key} » : history invalide")
        if "source" in spec:
            source, _, slot = spec["source"].partition(".")
            _check(slot in SLOTS.get(source, ()), f"prix « {key} » : source « {spec['source']} » inconnue")
        forced = env_price(spec["env"], env) if "env" in spec else None
        out[key] = dict(spec, history=history, forced=forced)
    return out


def price_offers(offers, tariffs, kva):
    """Offres avec leurs prix du moment : {tranche: [{since, price}]}, du plus ancien au plus récent.

    Un prix du .env s'applique à toutes les dates. S'il diffère du tarif officiel en vigueur, l'écart est donné dans
    « outdated ». Une offre à laquelle il manque un prix porte dans « missing » le message à afficher."""
    out = []
    for offer in offers:
        if "price_specs" not in offer:
            out.append(offer)
            continue
        prices, outdated, absent = {}, [], []
        for key, spec in offer["price_specs"].items():
            source, _, slot = spec.get("source", "").partition(".")
            official = tariffs.history(source, slot, kva) if source else []
            prices[key] = [{"since": None, "price": spec["forced"]}] if spec["forced"] else official or spec["history"]
            now = tariffs.current(source) if source else None
            price = now["kva"].get(str(kva), {}).get(slot) if now else None
            if spec["forced"] and price and abs(price - spec["forced"]) > 5e-5:
                outdated.append(f"{spec['env']} = {spec['forced']:.4f} au lieu de {price:.4f}".replace(".", ","))
            if not prices[key]:
                absent.append((key, spec, source))
        priced = dict(offer, prices=prices, outdated=outdated, missing="")
        if absent:
            auto = [source for _, _, source in absent if source]
            if auto and all(tariffs.known(source) for source in auto):
                priced["missing"] = f"offre non proposée en {kva} kVA"
            elif auto:
                priced["missing"] = "tarif officiel pas encore lu"
            else:
                names = [spec.get("env", key) for key, spec in offer["price_specs"].items()]
                priced["missing"] = f"Renseigner {' / '.join(names)} dans .env"
        out.append(priced)
    return out


def load_offers(tariffs_dir, env=os.environ):
    """Toutes les offres décrites, sans leurs prix (voir price_offers).

    L'offre dont le coût vient du Sheet (Tempo) est la référence du comparatif : toujours affichée, en tête."""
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
                    offer["price_specs"] = _price_specs(offer, env)
            except (ValueError, KeyError, TypeError) as exc:
                raise ValueError(f"{path}, offre « {offer.get('id', '?')} » : {exc}") from exc
            offers.append(offer)
    _check(sum(o.get("cost") == "sheet" for o in offers) == 1,
           f"{tariffs_dir} : une offre, et une seule, doit avoir « cost: sheet » (référence du comparatif)")
    return sorted(offers, key=lambda o: o.get("cost") != "sheet")


def optional_ids(offers):
    """Identifiants des offres que l'on peut masquer (toutes sauf la référence)."""
    return [o["id"] for o in offers if o.get("cost") != "sheet"]


def default_ids(offers, env=os.environ):
    """Offres affichées par défaut : OFFERS (identifiants séparés par des virgules) ; vide = toutes."""
    wanted = [w.strip() for w in env.get("OFFERS", "").split(",") if w.strip()]
    known = [o["id"] for o in offers]
    unknown = [w for w in wanted if w not in known]
    _check(not unknown, f"OFFERS : offre inconnue « {', '.join(unknown)} » (offres possibles : {', '.join(known)})")
    return [i for i in optional_ids(offers) if not wanted or i in wanted]
