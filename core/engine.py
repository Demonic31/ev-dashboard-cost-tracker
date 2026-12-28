"""Calculs du Sheet refaits en Python : fonctions pures, sans arrondi (le Sheet n'arrondit pas).

Une valeur absente vaut "" en sortie, pour garder le format de /api/data.
"""
from core.tempo import HC_END, HC_START, SLOT_LABELS, SLOTS, TEMPO_PRICES, is_hc, paris, prices_at, tempo_day

CHARGE_HEADERS = [
    "ID charge", "Début", "Fin", "% début", "% fin", "kWh batterie", "Compteur km", "kWh Bleu HC", "kWh Bleu HP",
    "kWh Blanc HC", "kWh Blanc HP", "kWh Rouge HC", "kWh Rouge HP", "Source", "Note", "Durée (h)",
    "Couleur Tempo (début)", "kWh facturés (compteur)", "Coût (€)", "€/kWh", "Km depuis charge préc.", "€/100 km",
    "Mois",
]
TRIP_HEADERS = ["ID trajet", "Début", "Fin", "Distance (km)", "Conso batterie (kWh)", "kWh/100 km",
                "Compteur km fin", "Mois"]


def _cell(value):
    return "" if value is None else value


def _date(text):
    return paris(text).strftime("%Y-%m-%dT%H:%M:%S") if text else ""


def _ratio(numerator, denominator, factor=1):
    return numerator / denominator * factor if denominator else ""


def _total(values):
    return sum(v for v in values if v not in (None, ""))


def effective_trips(trips):
    """Trajets pris en compte : une saisie manuelle fait foi sur sa plage horaire (les autres restent en base)."""
    manual = [(t["start_at"], t["end_at"]) for t in trips if t["manual"] and t["start_at"] and t["end_at"]]
    return [t for t in trips if t["manual"] or not t["end_at"]
            or not any(t["start_at"] < m_end and m_start < t["end_at"] for m_start, m_end in manual)]


def slot_costs(charge, colors, loss, grid=TEMPO_PRICES):
    """Coût par tranche, aux tarifs de la date civile du début ; None avant la première grille."""
    start = paris(charge["start_at"])
    prices = prices_at(start.date().isoformat(), grid)
    if prices is None:
        return None
    energy = charge["slots"]
    if sum(energy) <= 0:  # saisie sans tranches : tout sur la tranche du début
        slot = (colors.get(tempo_day(start), "BLEU"), "HC" if is_hc(start) else "HP")
        energy = [(charge["kwh"] or 0) if s == slot else 0 for s in SLOTS]
    return [kwh * price * loss for kwh, price in zip(energy, prices)]


def _first_reference(charge, trips):
    """Compteur de référence de la première recharge (formule U2) : fin des trajets des jours précédents, à défaut
    départ du premier trajet du jour. Comme dans le Sheet, une cellule vide compte pour 0 dans le départ."""
    day = paris(charge["start_at"]).date()
    end = max((t["mileage"] for t in trips
               if t["mileage"] is not None and t["end_at"] and paris(t["end_at"]).date() < day), default=0)
    if end > 0:
        return end
    return min(((t["mileage"] or 0) - (t["distance"] or 0) for t in trips if paris(t["start_at"]).date() == day),
               default=0)


def _charge_rows(charges, trips, colors, loss, grid):
    rows, costs_by_id, previous = [], {}, None
    for index, c in enumerate(charges):
        start = paris(c["start_at"])
        hours = (paris(c["end_at"]).timestamp() - start.timestamp()) / 3600 if c["end_at"] else ""
        costs = slot_costs(c, colors, loss, grid)
        if costs is not None:
            costs_by_id[c["id"]] = costs
        cost = sum(costs) if costs is not None else ""
        billed = c["kwh"] * loss if c["kwh"] is not None else ""
        reference = previous if index else _first_reference(c, trips) or None
        km = c["mileage"] - reference if c["mileage"] is not None and reference is not None else ""
        previous = c["mileage"]
        rows.append([
            c["id"], _date(c["start_at"]), _date(c["end_at"]), _cell(c["start_level"]), _cell(c["end_level"]),
            _cell(c["kwh"]), _cell(c["mileage"]), *c["slots"], _cell(c["source"]), "", hours,
            colors.get(tempo_day(start), "BLEU"), billed, cost,
            cost / billed if cost != "" and billed else "", km,
            cost / km * 100 if cost != "" and km != "" and km > 0 else "", start.strftime("%Y-%m"),
        ])
    return rows, costs_by_id


def _months(rows):
    months = []
    for month in sorted({r[22] for r in rows}):
        group = [r for r in rows if r[22] == month]
        kwh, cost, km = (_total(r[i] for r in group) for i in (17, 18, 20))
        months.append({"month": month, "charges": len(group), "kwh": kwh, "cost": cost, "km": km,
                       "eur_100km": _ratio(cost, km, 100)})
    return months


def _kpi(rows, trips):
    cost, billed, km = (_total(r[i] for r in rows) for i in (18, 17, 20))
    driven = [r for r in rows if r[20] != "" and r[20] > 0]
    distance = _total(t["distance"] for t in trips)
    measured = _total(t["distance"] for t in trips if t["kwh"] is not None and t["kwh"] > 0)
    values = [
        ("Coût total (€)", cost),
        ("kWh facturés", billed),
        ("Km parcourus", km),
        ("Coût / 100 km (€)", _ratio(_total(r[18] for r in driven), km, 100)),
        ("kWh / 100 km (compteur)", _ratio(_total(r[17] for r in driven), km, 100)),
        ("Prix moyen (€/kWh)", _ratio(cost, billed)),
        ("Nb recharges", len(rows)),
        ("Km (trajets enregistrés)", distance),
        ("kWh / 100 km (voiture)", _ratio(_total(t["kwh"] for t in trips), measured, 100)),
    ]
    return [{"label": label, "value": value} for label, value in values]


def compute(charges, trips, colors, loss, grid=TEMPO_PRICES):
    """Mêmes clés que shape() du dashboard, plus « slot_costs » {ID: coût des 6 tranches}."""
    charges = sorted(charges, key=lambda c: (c["start_at"], c["id"]))
    trips = sorted(effective_trips(trips), key=lambda t: (t["start_at"], t["id"]))
    rows, costs = _charge_rows(charges, trips, colors, loss, grid)
    energy = [sum(c["slots"][i] for c in charges) * loss for i in range(len(SLOTS))]
    total = sum(energy)
    return {
        "kpi": _kpi(rows, trips),
        "months": _months(rows),
        "tranches": [{"tranche": label, "kwh": kwh, "part": _ratio(kwh, total)}
                     for label, kwh in zip(SLOT_LABELS, energy)],
        "charges": {"headers": list(CHARGE_HEADERS), "rows": rows},
        "trips": {"headers": list(TRIP_HEADERS), "rows": [
            [t["id"], _date(t["start_at"]), _date(t["end_at"]), _cell(t["distance"]), _cell(t["kwh"]),
             _cell(t["kwh_100"]), _cell(t["mileage"]), paris(t["start_at"]).strftime("%Y-%m")] for t in trips]},
        "colors": [{"day": day, "color": color} for day, color in sorted(colors.items())],
        "hc_hours": [HC_START, HC_END],
        "loss_coef": loss,
        "tempo_prices": [{"since": since, "bleu": list(p[0:2]), "blanc": list(p[2:4]), "rouge": list(p[4:6])}
                         for since, p in grid],
        "slot_costs": costs,
    }
