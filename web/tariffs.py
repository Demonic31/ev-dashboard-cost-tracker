"""Tarifs officiels de l'électricité, relus une fois par jour.

- cre_base, cre_hphc, cre_tempo : tarifs réglementés, fichiers CSV de la CRE sur data.gouv.fr (historique depuis 2012) ;
- edf_zen_hc, edf_zen_flex : offres de marché, grille PDF d'EDF (seulement la grille en cours : chaque grille lue est
  gardée, l'historique se construit au fil du temps).

Une grille = {"since": date d'effet, "kva": {puissance: {tranche: €/kWh TTC, "subscription": €/mois TTC}}}. Les grilles
sont gardées dans DATA_DIR/tariffs.json, par source et date d'effet. Une lecture douteuse (colonne absente, titre
changé, prix aberrant) est refusée en bloc : les dernières grilles valides restent en service.
"""
import csv
import io
import json
import logging
import os
import re
import threading
import time
from datetime import date, datetime

import requests

log = logging.getLogger("dashboard.tariffs")
POWERS = (3, 6, 9, 12, 15, 18, 24, 30, 36)  # puissances des grilles, en kVA
DEFAULT_KVA = 6
SUBSCRIPTION = "subscription"
MAX_BYTES = 5_000_000
CRE_PAGE = ("https://www.data.gouv.fr/datasets/historique-des-tarifs-reglementes-de-vente-delectricite-"
            "pour-les-consommateurs-residentiels")
CRE_FILE = "https://www.data.gouv.fr/api/1/datasets/r/"
EDF_GRID = "https://particulier.edf.fr/content/dam/2-Actifs/Documents/Offres/grille-prix-zen-week-end.pdf"
MONTHS = ("janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre", "octobre", "novembre",
          "décembre")
TEMPO_SLOTS = [(f"{color}_{slot}", f"PART_VARIABLE_{slot.upper()}{color.capitalize()}_TTC")
               for color in ("bleu", "blanc", "rouge") for slot in ("hc", "hp")]


class TariffError(ValueError):
    """Contenu lu mais inexploitable : le format de la source a sans doute changé."""


def number(text):
    return float(text.replace(",", "."))


def check_grid(grid, pairs):
    """Refuse une grille incomplète ou aux prix aberrants ; pairs : (tranche la moins chère, tranche la plus chère)."""
    if not {"6", "9", "12"} <= set(grid["kva"]):
        raise TariffError(f"grille du {grid['since']} : puissances 6, 9 ou 12 kVA absentes")
    for kva, prices in grid["kva"].items():
        for name, value in prices.items():
            low, high = (1, 500) if name == SUBSCRIPTION else (0.03, 3)
            if not low <= value <= high:
                raise TariffError(f"grille du {grid['since']}, {kva} kVA : valeur aberrante ({name} = {value})")
        if any(prices[a] > prices[b] for a, b in pairs):
            raise TariffError(f"grille du {grid['since']}, {kva} kVA : prix incohérents")
    return grid


def parse_cre(content, columns, pairs=()):
    """Fichier CSV de la CRE -> grilles. columns : [(tranche, colonne TTC)]. Les lignes sans prix sont ignorées."""
    rows = csv.DictReader(io.StringIO(content.decode("utf-8-sig", "replace")), delimiter=";")
    needed = {"DATE_DEBUT", "P_SOUSCRITE", "PART_FIXE_TTC", *(c for _, c in columns)}
    absent = needed - set(rows.fieldnames or [])
    if absent:
        raise TariffError(f"colonnes absentes : {', '.join(sorted(absent))}")
    grids = {}
    for row in rows:
        values = [(row[c] or "").strip() for _, c in columns]
        fixed = (row["PART_FIXE_TTC"] or "").strip()
        if not all(values) or not fixed:
            continue
        try:
            since = datetime.strptime(row["DATE_DEBUT"].strip(), "%d/%m/%Y").date().isoformat()
            prices = {name: number(v) for (name, _), v in zip(columns, values)}
            prices[SUBSCRIPTION] = round(number(fixed) / 12, 2)
            kva = str(int(row["P_SOUSCRITE"]))
        except ValueError as exc:
            raise TariffError(f"ligne illisible ({exc})") from exc
        grids.setdefault(since, {"since": since, "kva": {}})["kva"][kva] = prices
    if not grids:
        raise TariffError("aucun tarif dans le fichier")
    # seule la grille la plus récente est vérifiée à fond : les anciennes n'ont pas toutes les puissances
    check_grid(grids[max(grids)], pairs)
    return list(grids.values())


def pdf_text(content):
    from pypdf import PdfReader  # pylint: disable=import-outside-toplevel  (utile seulement ici)
    from pypdf.errors import PyPdfError  # pylint: disable=import-outside-toplevel
    try:
        return "\n".join(page.extract_text() for page in PdfReader(io.BytesIO(content)).pages)
    except (PyPdfError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise TariffError(f"PDF illisible ({exc})") from exc


# Tableaux de la grille EDF : titre, en-têtes attendus (dans l'ordre), tranche de chaque colonne de prix
EDF_TABLES = {
    "edf_zen_hc": ("Option Heures Creuses + WE",
                   "Heures Pleines Semaine Heures Creuses Semaine Heures Pleines Week-End Heures Creuses Week-End",
                   ("high", "low", "low", "low"), [("low", "high")]),
    "edf_zen_flex": ("Option Flex",
                     "Heures Creuses Jour Éco Heures Pleines Jour Éco Heures Creuses Jour Sobriété Heures Pleines Jour Sobriété",
                     ("eco_hc", "eco_hp", "sob_hc", "sob_hp"), [("eco_hc", "eco_hp"), ("sob_hc", "sob_hp")]),
}


def parse_edf(text):
    """Texte de la grille EDF Zen -> {source: [grille]}."""
    text = re.sub(r"\s+", " ", text)
    found = re.search(r"Applicable à compter du (\d{1,2})(?:er)? (\w+) (\d{4})", text)
    if not found or found[2].lower() not in MONTHS:
        raise TariffError("date d'effet introuvable dans la grille EDF")
    try:
        since = date(int(found[3]), MONTHS.index(found[2].lower()) + 1, int(found[1])).isoformat()
    except ValueError as exc:
        raise TariffError(f"date d'effet invalide ({exc})") from exc
    out = {}
    for source, (title, headers, slots, pairs) in EDF_TABLES.items():
        # d'un titre au suivant ; les en-têtes complets garantissent l'ordre des colonnes
        start = text.find(title + " (TTC)")
        if start < 0:
            raise TariffError(f"tableau « {title} » introuvable dans la grille EDF")
        table = re.split(r" Option | Majoration ", text[start + len(title):])[0]
        if headers not in table or "Prix du kWh (cts €/kWh)" not in table:
            raise TariffError(f"colonnes du tableau « {title} » modifiées")
        grid = {"since": since, "kva": {}}
        body = table.split(headers, 1)[1]
        row = r"(\d{1,2}) (\d+,\d{2})" + r" (\d+,\d{2})" * len(slots) + r"(?= |$)"
        for match in re.finditer(row, body):
            prices = {}
            for slot, value in zip(slots, match.groups()[2:]):
                value = round(number(value) / 100, 4)
                if prices.setdefault(slot, value) != value:
                    raise TariffError(f"« {title} » : les heures creuses et le week-end n'ont plus le même prix")
            prices[SUBSCRIPTION] = number(match[2])
            grid["kva"][match[1]] = prices
        if re.sub(row, "", body).strip():
            raise TariffError(f"lignes du tableau « {title} » illisibles")
        out[source] = [check_grid(grid, pairs)]
    return out


def cre(source, columns, pairs=()):
    return lambda content: {source: parse_cre(content, columns, pairs)}


# Fichiers à lire : nom affiché, page de référence, adresse, lecture (contenu -> {source: grilles}), sources produites
FILES = [
    {"key": "cre_base", "name": "CRE, option Base", "page": CRE_PAGE, "url": CRE_FILE + "c13d05e5-9e55-4d03-bf7e-042a2ade7e49",
     "sources": ["cre_base"], "parse": cre("cre_base", [("all", "PART_VARIABLE_TTC")])},
    {"key": "cre_hphc", "name": "CRE, option Heures creuses", "page": CRE_PAGE,
     "url": CRE_FILE + "f7303b3a-93c7-4242-813d-84919034c416", "sources": ["cre_hphc"],
     "parse": cre("cre_hphc", [("hc", "PART_VARIABLE_HC_TTC"), ("hp", "PART_VARIABLE_HP_TTC")], [("hc", "hp")])},
    {"key": "cre_tempo", "name": "CRE, option Tempo", "page": CRE_PAGE, "url": CRE_FILE + "0c3d1d36-c412-4620-8566-e5cbb4fa2b5a",
     "sources": ["cre_tempo"], "parse": cre("cre_tempo", TEMPO_SLOTS, [(f"{c}_hc", f"{c}_hp") for c in ("bleu", "blanc", "rouge")])},
    {"key": "edf_zen", "name": "EDF, offres Zen", "page": EDF_GRID, "url": EDF_GRID, "sources": list(EDF_TABLES),
     "parse": lambda content: parse_edf(pdf_text(content))},
]
# Tranches de chaque source, pour vérifier les descriptions d'offres (tariffs/<fournisseur>/offers.json)
SLOTS = {"cre_base": {"all"}, "cre_hphc": {"hc", "hp"}, "cre_tempo": {name for name, _ in TEMPO_SLOTS},
         **{source: set(table[2]) for source, table in EDF_TABLES.items()}}


def subscribed_kva(env=os.environ):
    """Puissance souscrite (SUBSCRIBED_KVA) : elle choisit la ligne des grilles. Vide = 6 kVA."""
    text = env.get("SUBSCRIBED_KVA", "").strip().lower().removesuffix("kva").strip()
    if not text:
        return DEFAULT_KVA
    if not text.isdigit() or int(text) not in POWERS:
        raise ValueError(f"SUBSCRIBED_KVA : puissance inconnue « {text} » (possibles : {', '.join(map(str, POWERS))})")
    return int(text)


class Tariffs:
    """Grilles par source, relues chaque jour (toutes les heures après un échec) et gardées dans DATA_DIR."""

    def __init__(self, data_dir, interval=86400, retry=3600, start=True):
        self.file = os.path.join(data_dir, "tariffs.json") if data_dir else None
        self.grids, self.status = {}, {f["key"]: {} for f in FILES}  # {source: {since: grille}}, {fichier: état}
        self.interval, self.retry, self.lock = interval, retry, threading.Lock()
        self.http = requests.Session()
        self.load()
        if start:
            threading.Thread(target=self.loop, daemon=True, name="tariffs").start()

    def load(self):
        if not self.file or not os.path.isfile(self.file):
            return
        try:
            with open(self.file, encoding="utf-8") as f:
                saved = json.load(f)
            self.grids = {source: {g["since"]: g for g in grids} for source, grids in saved["grids"].items()}
            for key, fetched_at in saved["fetched_at"].items():
                if key in self.status:
                    self.status[key]["fetched_at"] = fetched_at
            log.info("tarifs : %d grille(s) en cache", sum(map(len, self.grids.values())))
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            self.grids = {}
            log.warning("tarifs : cache illisible (%s)", exc)

    def save(self):
        if not self.file:
            return
        content = {"grids": {s: [g[k] for k in sorted(g)] for s, g in self.grids.items()},
                   "fetched_at": {k: s["fetched_at"] for k, s in self.status.items() if s.get("fetched_at")}}
        tmp = self.file + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(content, f, sort_keys=True)
            os.replace(tmp, self.file)
        except OSError as exc:
            log.warning("tarifs : écriture du cache impossible (%s)", exc)

    def download(self, url):
        with self.http.get(url, timeout=30, stream=True) as resp:
            resp.raise_for_status()
            content = b""
            for chunk in resp.iter_content(65536):
                content += chunk
                if len(content) > MAX_BYTES:
                    raise TariffError("fichier trop gros")
            return content

    def refresh(self):
        """Relit tous les fichiers ; vrai si tous ont été lus."""
        ok = True
        for spec in FILES:
            try:
                read = spec["parse"](self.download(spec["url"]))
            except (requests.RequestException, TariffError) as exc:
                ok = False
                # le détail d'une erreur réseau (adresse, proxy…) reste dans les logs
                message = str(exc) if isinstance(exc, TariffError) else "source injoignable"
                log.warning("tarifs %s : %s", spec["name"], exc)
                with self.lock:
                    self.status[spec["key"]].update(error=message, invalid=isinstance(exc, TariffError))
                continue
            with self.lock:
                for source, grids in read.items():
                    self.grids.setdefault(source, {}).update({g["since"]: g for g in grids})
                self.status[spec["key"]] = {"fetched_at": datetime.now().astimezone().isoformat(timespec="seconds")}
            log.info("tarifs %s : %s", spec["name"], ", ".join(f"en vigueur depuis le {self.current(s)['since']}"
                                                               for s in spec["sources"][:1] if self.current(s)))
        with self.lock:
            self.save()
        return ok

    def loop(self):
        while True:
            try:
                ok = self.refresh()
            except Exception:  # pylint: disable=broad-except  (la tâche de fond ne doit jamais s'arrêter)
                log.exception("tarifs : relecture interrompue")
                ok = False
            time.sleep(self.interval if ok else self.retry)

    def history(self, source, slot, kva):
        """[{since, price}] d'une tranche pour une puissance, du plus ancien au plus récent."""
        with self.lock:
            grids = [g for _, g in sorted(self.grids.get(source, {}).items())]
        return [{"since": g["since"], "price": g["kva"][str(kva)][slot]} for g in grids if slot in g["kva"].get(str(kva), {})]

    def known(self, source):
        with self.lock:
            return bool(self.grids.get(source))

    def current(self, source, day=None):
        """Grille en vigueur un jour donné (aujourd'hui par défaut)."""
        day = day or date.today().isoformat()
        with self.lock:
            grids = self.grids.get(source, {})
            past = [since for since in grids if since <= day]
            return grids[max(past)] if past else None

    def sources(self):
        """État de chaque fichier, pour « Sources et crédits »."""
        out = []
        for spec in FILES:
            current = self.current(spec["sources"][0])
            out.append({"key": spec["key"], "name": spec["name"], "url": spec["page"],
                        "since": current["since"] if current else None, **self.status[spec["key"]]})
        return out

    def alerts(self, tempo_prices, offers, kva, stale_days=3):
        """Messages à montrer sous le comparatif : grille Tempo du Sheet en retard, prix du .env dépassés, source en panne."""
        out = []
        tempo = self.current("cre_tempo")
        row = tempo and (tempo["kva"].get(str(kva)) or tempo["kva"]["6"])
        if row and tempo_prices:
            day = datetime.strptime(tempo["since"], "%Y-%m-%d").strftime("%d/%m/%Y")
            sheet = next((g for g in tempo_prices if g["since"] == tempo["since"]), None)
            if not sheet:
                out.append(f"Nouveau tarif Tempo du {day} absent de l'onglet Paramètres du Sheet : le coût Tempo utilise l'ancien.")
            elif any(abs(row[f"{c}_{s}"] - sheet[c][i]) > 5e-5 for c in ("bleu", "blanc", "rouge") for i, s in enumerate(("hc", "hp"))):
                out.append(f"Tarif Tempo du {day} : l'onglet Paramètres du Sheet ne correspond pas à la grille officielle.")
        for offer in offers:
            if offer.get("outdated"):
                out.append(f"{offer['name']} : prix du .env différents du tarif officiel ({', '.join(offer['outdated'])}).")
        used = {spec.get("source", "").split(".")[0] for o in offers for spec in o.get("price_specs", {}).values()
                if not spec.get("forced")} | {"cre_tempo"}
        for spec in FILES:
            state = self.status[spec["key"]]
            if not state.get("error") or not used & set(spec["sources"]):
                continue
            last = state.get("fetched_at")
            age = (datetime.now().astimezone() - datetime.fromisoformat(last)).days if last else None
            if state["invalid"] or age is None or age >= stale_days:
                out.append(f"Tarifs {spec['name']} : lecture impossible ({state['error']})"
                           + (", derniers prix connus conservés." if last else "."))
        return out
