"""Tarifs officiels de l'électricité, relus une fois par jour.

- cre_base, cre_hphc, cre_tempo : tarifs réglementés, fichiers CSV de la CRE sur data.gouv.fr (historique depuis 2012) ;
- edf_zen_hc, edf_zen_flex : offres de marché, grille PDF d'EDF (seulement la grille en cours : chaque grille lue est
  gardée, l'historique se construit au fil du temps) ;
- te_charge_heures, te_heures_eco_plus : grilles PDF de TotalEnergies, rééditées chaque mois (même principe) ;
- gdb_novafixe : Gaz de Bordeaux, relevés hebdomadaires du comparateur energie-info.fr republiés par Boncourant
  (jeu de données ouvert ; la date d'une grille est celle du premier relevé à ce prix) ;
- te_eclair : jours Éclair de Heures Eco+, page « historique » du site de TotalEnergies (un calendrier, pas une grille).

Une grille = {"since": date d'effet, "kva": {puissance: {tranche: €/kWh TTC, "subscription": €/mois TTC}}}. Les grilles
et calendriers sont gardés dans DATA_DIR/tariffs.json, par source et date d'effet. Une lecture douteuse (colonne absente, titre
changé, prix aberrant) est refusée en bloc : les dernières grilles valides restent en service.
"""
import csv
import html
import io
import json
import logging
import os
import re
import threading
import time
import unicodedata
from datetime import date, datetime, timedelta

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
TE_GRID = ("https://www.totalenergies.fr/fileadmin/Digital/Groupe/PDF/Documents_contractuels/Particuliers/"
           "Tarifs_TotalEnergies/fr/grille-tarifaire-{}-particuliers.pdf")
TE_ECLAIR = ("https://www.totalenergies.fr/particuliers/electricite/offres-d-electricite/"
             "offre-heures-eco-plus-electricite/historique-jours-eclair")
SURVEY_PAGE = ("https://www.data.gouv.fr/datasets/offres-de-fourniture-delectricite-relevees-chaque-semaine-"
               "particuliers-et-professionnels-jusqua-36-kva")
SURVEY_FILE = "https://boncourant.fr/data/offres-fourniture-electricite/offres-particuliers.csv"
SURVEY_CREDIT = ("Source : comparateur d'offres du Médiateur national de l'énergie (energie-info.fr), relevé du {}")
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


def month_number(text):
    """Mois en toutes lettres ou abrégé (« déc. », « juil. ») -> 1 à 12 ; None s'il est inconnu ou ambigu."""
    def plain(word):
        return unicodedata.normalize("NFD", word.lower()).encode("ascii", "ignore").decode().rstrip(".")
    found = [i for i, name in enumerate(MONTHS, 1) if len(plain(text)) >= 3 and plain(name).startswith(plain(text))]
    return found[0] if len(found) == 1 else None


# Grilles TotalEnergies : en-têtes et horaires attendus, tranche de chaque couple de prix HT / TTC
TE_TABLES = {
    "te_charge_heures": ("Heures Pleines Heures Creuses Heures Super Creuses HT TTC", r"Heures Super Creuses \(2h ?- ?6h\)",
                         ("hp", "hc", "hsc"), [("hsc", "hc"), ("hc", "hp")]),
    "te_heures_eco_plus": ("Heures Pleines Heures Creuses Heures de Vigilance Offre Heures Eco+",
                           r"Heures de Vigilance \(de 7h à 10h et de 17h à 20h\)",
                           ("hp", "hc", "vigilance"), [("hc", "hp"), ("hp", "vigilance")]),
}


def parse_total(source, text):
    """Texte d'une grille TotalEnergies -> {source: [grille]}. La date est celle de l'édition, en tête du document."""
    headers, hours, slots, pairs = TE_TABLES[source]
    text = re.sub(r"\s+", " ", text).strip()
    found = re.match(r"(\d{1,2})(?:er)? ([^\W\d]+\.?) (\d{4}) ", text)
    month = month_number(found[2]) if found else None
    if not month:
        raise TariffError("date introuvable dans la grille TotalEnergies")
    try:
        since = date(int(found[3]), month, int(found[1])).isoformat()
    except ValueError as exc:
        raise TariffError(f"date invalide ({exc})") from exc
    if headers not in text or "Prix du kWh (en €/kWh)" not in text:
        raise TariffError("colonnes de la grille TotalEnergies modifiées")
    if not re.search(hours, text, re.I):
        raise TariffError("horaires de l'offre TotalEnergies modifiés ou introuvables")
    grid = {"since": since, "kva": {}}
    price = r" (\d+,\d{4})"
    for row in re.finditer(r"(?<![\d,])(\d{1,2}) kVA (\d+,\d{2}) (\d+,\d{2})" + price * 2 * len(slots) + r"(?![\d,])", text):
        values = [number(v) for v in row.groups()[1:]]
        if any(ttc <= ht for ht, ttc in zip(values[::2], values[1::2])):
            raise TariffError("prix HT et TTC de la grille TotalEnergies incohérents")
        if int(row[1]) in POWERS:
            grid["kva"][row[1]] = {SUBSCRIPTION: values[1], **dict(zip(slots, values[3::2]))}
    absent = [str(p) for p in POWERS if p >= 6 and str(p) not in grid["kva"]]
    if absent:
        raise TariffError(f"lignes de la grille TotalEnergies illisibles ({', '.join(absent)} kVA)")
    return {source: [check_grid(grid, pairs)]}


def parse_eclair(content):
    """Page « historique » de TotalEnergies -> {année: [jours Éclair]}. Tout texte inattendu dans la liste est refusé."""
    text = re.sub(r"<(script|style)\b.*?</\1>", "", content.decode("utf-8", "replace"), flags=re.S | re.I)
    text = re.sub(r"</?(?:p|div|li|ul|a|h\d)\b[^>]*>", "\n", text)
    text = html.unescape(re.sub(r"<[^>]+>", "", text))
    lines = [" ".join(line.split()) for line in text.splitlines()]
    lines = [line for line in lines if line]
    first = next((i for i, line in enumerate(lines) if re.match(r"historique des jours [eé]clairs? par ann[eé]e", line, re.I)), None)
    if first is None:
        raise TariffError("historique des jours Éclair introuvable")
    years, year = {}, None
    for line in lines[first + 1:]:
        if re.match(r"heures de vigilance", line, re.I):
            break
        if re.fullmatch(r"20\d\d", line):
            year = line
            years[year] = []
            continue
        found = re.fullmatch(r"(\d{1,2})(?: ?er)? ([^\W\d]+\.?)", line)
        month = month_number(found[2]) if found else None
        if not year or not month:
            raise TariffError(f"jours Éclair : « {line[:40]} » inattendu")
        try:
            day = date(int(year), month, int(found[1]))
        except ValueError as exc:
            raise TariffError(f"jours Éclair : date invalide ({exc})") from exc
        if not eclair_season(day):
            raise TariffError(f"jours Éclair : {day.isoformat()} hors saison")
        years[year].append(day.isoformat())
    else:
        raise TariffError("fin de l'historique des jours Éclair introuvable")
    if not any(years.values()) or any(len(days) > 20 for days in years.values()):
        raise TariffError("jours Éclair : liste vide ou de plus de 20 jours dans une année")
    return years


def eclair_season(day):
    """Un jour Éclair n'est possible que du 15 octobre au 15 avril."""
    return (day.month, day.day) >= (10, 15) or (day.month, day.day) <= (4, 15)


# Offres suivies dans les relevés hebdomadaires : (fournisseur, offre), option HP/HC
SURVEY_OFFERS = {"gdb_novafixe": ("GAZ DE BORDEAUX", "NOVAFIXE ELEC")}


def parse_survey(content):
    """CSV des relevés -> {source: grilles}, une par changement de prix ; « survey » : date du dernier relevé."""
    rows = csv.DictReader(io.TextIOWrapper(io.BytesIO(content), "utf-8-sig", "replace", newline=""))
    columns = {"hc": "prix_kwh_hc_ttc_eur", "hp": "prix_kwh_hp_ttc_eur", SUBSCRIPTION: "abonnement_mensuel_ttc_eur"}
    absent = {"date_releve", "reseau", "puissance_kva", "option", "fournisseur", "offre", *columns.values()} - set(rows.fieldnames or [])
    if absent:
        raise TariffError(f"colonnes absentes : {', '.join(sorted(absent))}")
    wanted = {names: source for source, names in SURVEY_OFFERS.items()}
    found, last = {source: {} for source in SURVEY_OFFERS}, ""
    for row in rows:
        last = max(last, row["date_releve"] or "")
        source = wanted.get((row["fournisseur"], row["offre"]))
        if not source or row["reseau"] != "enedis" or row["option"] != "hp_hc":
            continue
        try:
            since = date.fromisoformat(row["date_releve"]).isoformat()
            prices = {name: round(number(row[column]), 4) for name, column in columns.items()}
            kva = str(int(row["puissance_kva"]))
        except (ValueError, TypeError, AttributeError) as exc:
            raise TariffError(f"relevé illisible ({exc})") from exc
        found[source].setdefault(since, {"since": since, "kva": {}})["kva"][kva] = prices
    out = {}
    for source, grids in found.items():
        if last not in grids:
            raise TariffError(f"offre « {SURVEY_OFFERS[source][1]} » absente du dernier relevé")
        out[source] = []
        for _, grid in sorted(grids.items()):
            check_grid(grid, [("hc", "hp")])
            if not out[source] or out[source][-1]["kva"] != grid["kva"]:
                out[source].append(grid)
    return out | {"survey": last}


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
    # « monthly » : grille rééditée chaque mois, gardée seulement si ses prix changent
    {"key": "te_charge_heures", "name": "TotalEnergies, Charge'Heures", "page": TE_GRID.format("charge-heures"),
     "url": TE_GRID.format("charge-heures"), "sources": ["te_charge_heures"], "monthly": True,
     "parse": lambda content: parse_total("te_charge_heures", pdf_text(content))},
    {"key": "te_heures_eco_plus", "name": "TotalEnergies, Heures Eco+", "page": TE_GRID.format("heures-eco-plus"),
     "url": TE_GRID.format("heures-eco-plus"), "sources": ["te_heures_eco_plus"], "monthly": True,
     "parse": lambda content: parse_total("te_heures_eco_plus", pdf_text(content))},
    {"key": "gdb_novafixe", "name": "Gaz de Bordeaux, NovaFixe Élec", "page": SURVEY_PAGE, "url": SURVEY_FILE,
     "sources": list(SURVEY_OFFERS), "monthly": True, "max_bytes": 60_000_000, "parse": parse_survey},
    {"key": "te_eclair", "name": "TotalEnergies, jours Éclair", "page": TE_ECLAIR, "url": TE_ECLAIR, "sources": [],
     "calendar": "te_eclair", "parse": parse_eclair},
]
# Tranches de chaque source, pour vérifier les descriptions d'offres (tariffs/<fournisseur>/offers.json)
SLOTS = {"cre_base": {"all"}, "cre_hphc": {"hc", "hp"}, "cre_tempo": {name for name, _ in TEMPO_SLOTS},
         **{source: {"hc", "hp"} for source in SURVEY_OFFERS},
         **{source: set(table[2]) for source, table in (EDF_TABLES | TE_TABLES).items()}}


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
        self.calendars = {}  # {calendrier: {année: [jours]}}
        self.survey = ""  # date du dernier relevé du comparateur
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
            self.calendars = {name: {year: list(days) for year, days in years.items()}
                              for name, years in saved.get("calendars", {}).items()}
            self.survey = str(saved.get("survey", ""))
            for key, fetched_at in saved["fetched_at"].items():
                if key in self.status:
                    self.status[key]["fetched_at"] = fetched_at
            log.info("tarifs : %d grille(s) en cache", sum(map(len, self.grids.values())))
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            self.grids, self.calendars = {}, {}
            log.warning("tarifs : cache illisible (%s)", exc)

    def save(self):
        if not self.file:
            return
        content = {"grids": {s: [g[k] for k in sorted(g)] for s, g in self.grids.items()},
                   "calendars": self.calendars, "survey": self.survey,
                   "fetched_at": {k: s["fetched_at"] for k, s in self.status.items() if s.get("fetched_at")}}
        tmp = self.file + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(content, f, sort_keys=True)
            os.replace(tmp, self.file)
        except OSError as exc:
            log.warning("tarifs : écriture du cache impossible (%s)", exc)

    def download(self, url, max_bytes=MAX_BYTES):
        with self.http.get(url, timeout=30, stream=True) as resp:
            resp.raise_for_status()
            content = bytearray()
            for chunk in resp.iter_content(65536):
                content += chunk
                if len(content) > max_bytes:
                    raise TariffError("fichier trop gros")
            return bytes(content)

    def refresh(self):
        """Relit tous les fichiers ; vrai si tous ont été lus."""
        ok = True
        for spec in FILES:
            try:
                read = spec["parse"](self.download(spec["url"], spec.get("max_bytes", MAX_BYTES)))
            except (requests.RequestException, TariffError) as exc:
                ok = False
                # le détail d'une erreur réseau (adresse, proxy…) reste dans les logs
                message = str(exc) if isinstance(exc, TariffError) else "source injoignable"
                log.warning("tarifs %s : %s", spec["name"], exc)
                with self.lock:
                    self.status[spec["key"]].update(error=message, invalid=isinstance(exc, TariffError))
                continue
            with self.lock:
                if "calendar" in spec:
                    self.calendars.setdefault(spec["calendar"], {}).update(read)  # une année retirée de la page est gardée
                else:
                    self.survey = read.pop("survey", self.survey)
                    self.store(read, spec.get("monthly"))
                self.status[spec["key"]] = {"fetched_at": datetime.now().astimezone().isoformat(timespec="seconds")}
            if "calendar" in spec:
                log.info("tarifs %s : %d jour(s) listé(s)", spec["name"], sum(map(len, read.values())))
                continue
            log.info("tarifs %s : %s", spec["name"], ", ".join(f"en vigueur depuis le {self.current(s)['since']}"
                                                               for s in spec["sources"][:1] if self.current(s)))
        with self.lock:
            self.save()
        return ok

    def store(self, read, monthly):
        for source, grids in read.items():
            known = self.grids.setdefault(source, {})
            for grid in grids:
                before = [since for since in known if since < grid["since"]]
                if not monthly or not before or known[max(before)]["kva"] != grid["kva"]:
                    known[grid["since"]] = grid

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

    def calendar(self, name, lag=7):
        """{jour: "eclair" ou "normal"} pour la saison. La page ne liste que les jours Éclair : un jour absent n'est
        dit normal que s'il précède le dernier jour listé, ou s'il a plus d'une semaine ; sinon il reste inconnu."""
        with self.lock:
            listed = sorted(day for days in self.calendars.get(name, {}).values() for day in days)
            fetched = next((self.status[f["key"]].get("fetched_at") for f in FILES if f.get("calendar") == name), None)
        if not listed:
            return {}
        end = date.fromisoformat(listed[-1])
        if fetched:
            end = max(end, datetime.fromisoformat(fetched).date() - timedelta(days=lag))
        day, out = date.fromisoformat(listed[0]), {}
        while day <= end:
            if eclair_season(day):
                out[day.isoformat()] = "normal"
            day += timedelta(days=1)
        return out | dict.fromkeys(listed, "eclair")

    def sources(self):
        """État de chaque fichier, pour « Sources et crédits »."""
        out = []
        for spec in FILES:
            current = self.current(spec["sources"][0]) if spec["sources"] else None
            out.append({"key": spec["key"], "name": spec["name"], "url": spec["page"], "calendar": "calendar" in spec,
                        "since": current["since"] if current else None,
                        "credit": SURVEY_CREDIT.format(date.fromisoformat(self.survey).strftime("%d/%m/%Y"))
                        if spec["url"] == SURVEY_FILE and self.survey else "", **self.status[spec["key"]]})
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
                if not spec.get("forced")} | {"cre_tempo"} | {o["calendar"]["source"] for o in offers if "calendar" in o}
        for spec in FILES:
            state = self.status[spec["key"]]
            if not state.get("error") or not used & {*spec["sources"], spec.get("calendar")}:
                continue
            last = state.get("fetched_at")
            age = (datetime.now().astimezone() - datetime.fromisoformat(last)).days if last else None
            if state["invalid"] or age is None or age >= stale_days:
                out.append(f"Tarifs {spec['name']} : lecture impossible ({state['error']})"
                           + ("." if not last else ", derniers jours connus conservés." if "calendar" in spec
                              else ", derniers prix connus conservés."))
        return out
