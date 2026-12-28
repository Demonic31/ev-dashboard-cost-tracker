"""Lignes du Sheet (valeurs brutes de l'API, dates en numéro de série à l'heure de Paris) : conversion vers la
forme de la base et comparaison avec les calculs Python. Fonctions pures, aucun accès réseau."""
import re
from datetime import datetime, timedelta

from core.tempo import PARIS, SLOT_LABELS, iso_utc

SHEET_EPOCH = datetime(1899, 12, 30)
RANGES = {
    "kpi": "Dashboard!A3:I4",
    "months": "Dashboard!A7:F40",
    "tranches": "Dashboard!H7:J13",
    "charges": "Recharges!A1:W",
    "trips": "Trajets!A1:H",
    "colors": "'Couleurs Tempo'!A1:B",
    "settings": "'Paramètres'!B10:B12",
    "tempo_grid": "'Paramètres'!A4:G8",
}
TOLERANCE = 1e-6
# La synchro ne réécrit pas dans le Sheet une date qui a bougé de moins de 5e-4 jour (43,2 s) : ce n'est pas un écart
DATE_TOLERANCE = 44  # secondes
DURATION_TOLERANCE = 2 * DATE_TOLERANCE / 3600  # heures : début et fin peuvent bouger chacun
NOTE_COLUMN, DURATION_COLUMN = 14, 15
SLOT_COLUMNS = range(7, 13)


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _empty(value):
    return value is None or value == ""


def _get(row, i):
    """L'API omet les cellules vides en fin de ligne."""
    return row[i] if i < len(row) else ""


def _number(value):
    return value if _is_number(value) else None


def _serial_to_wall(value):
    """Numéro de série -> date murale, à la seconde la plus proche."""
    return SHEET_EPOCH + timedelta(seconds=round(value * 86400))


def serial_to_utc(value):
    if not _is_number(value):
        return None
    return iso_utc(_serial_to_wall(value).replace(tzinfo=PARIS))


def serial_to_day(value):
    return _serial_to_wall(value).date().isoformat() if _is_number(value) else None


def is_manual(row_id):
    return not str(row_id).startswith(("C-", "T-"))


def _base_row(row):
    row_id, start = _get(row, 0), serial_to_utc(_get(row, 1))
    if _empty(row_id) or start is None:
        return None
    return {"id": str(row_id), "start_at": start, "end_at": serial_to_utc(_get(row, 2)),
            "manual": is_manual(row_id)}


def charge_from_row(row):
    """Ligne A:N de « Recharges » -> recharge, None sans ID ou sans début."""
    charge = _base_row(row)
    if charge is None:
        return None
    source = _get(row, 13)
    charge.update(start_level=_number(_get(row, 3)), end_level=_number(_get(row, 4)), kwh=_number(_get(row, 5)),
                  mileage=_number(_get(row, 6)), slots=[_number(_get(row, i)) or 0 for i in SLOT_COLUMNS],
                  source=None if _empty(source) else str(source))
    return charge


def trip_from_row(row):
    """Ligne A:G de « Trajets » -> trajet, None sans ID ou sans début."""
    trip = _base_row(row)
    if trip is None:
        return None
    trip.update(distance=_number(_get(row, 3)), kwh=_number(_get(row, 4)), kwh_100=_number(_get(row, 5)),
                mileage=_number(_get(row, 6)))
    return trip


def colors_from_rows(rows):
    """Lignes A:B de « Couleurs Tempo » -> {jour: couleur}. Comme VLOOKUP, le premier jour trouvé l'emporte."""
    colors = {}
    for row in rows:
        day, color = serial_to_day(_get(row, 0)), _get(row, 1)
        if day and not _empty(color):
            colors.setdefault(day, str(color).upper())
    return colors


# --------------------------------------------------------------------------- comparaison

def _same(sheet, computed, tolerance=TOLERANCE):
    if _empty(sheet) or _empty(computed):
        return _empty(sheet) and _empty(computed)
    if _is_number(sheet) and _is_number(computed):
        return abs(sheet - computed) <= tolerance
    return str(sheet).strip() == str(computed).strip()


def _show(value):
    if _empty(value):
        return "vide"
    return f"{value:.10g}" if _is_number(value) else str(value)


def _diff(gaps, label, sheet, computed, tolerance=TOLERANCE, zero=False):
    """Ajoute un écart si les valeurs diffèrent ; `zero` : une cellule vide vaut 0."""
    a, b = (0 if zero and _empty(v) else v for v in (sheet, computed))
    if not _same(a, b, tolerance):
        gaps.append(f"{label} : Sheet {_show(sheet)}, SQLite {_show(computed)}")


def _pair(gaps, label, sheet, computed):
    """Parcourt deux dictionnaires de lignes ; signale celles présentes d'un seul côté."""
    for key in sorted(set(sheet) | set(computed)):
        if key not in computed:
            gaps.append(f"{label} {key} : présent dans le Sheet, absent du calcul SQLite")
        elif key not in sheet:
            gaps.append(f"{label} {key} : absent du Sheet, présent dans le calcul SQLite")
        else:
            yield key, sheet[key], computed[key]


def _compare_kpi(gaps, rows, computed):
    headers = rows[0] if rows else []
    values = rows[1] if len(rows) > 1 else []
    sheet = {h: _get(values, i) for i, h in enumerate(headers)}
    for kpi in computed:
        if kpi["label"] in sheet:
            _diff(gaps, kpi["label"], sheet[kpi["label"]], kpi["value"])
        else:
            gaps.append(f"{kpi['label']} : indicateur absent du Sheet")


def _compare_months(gaps, rows, computed):
    for row in rows:
        errors = [v for v in row if isinstance(v, str) and v.startswith("#")]
        if errors:
            gaps.append(f"Par mois : cellule en erreur dans le Sheet ({errors[0]})")
    sheet = {r[0]: r for r in rows[1:] if r and isinstance(r[0], str) and re.fullmatch(r"\d{4}-\d{2}", r[0])}
    for month, row, data in _pair(gaps, "Mois", sheet, {m["month"]: m for m in computed}):
        for i, (key, label) in enumerate((("charges", "Recharges"), ("kwh", "kWh"), ("cost", "Coût (€)"),
                                          ("km", "Km"), ("eur_100km", "€/100 km")), start=1):
            _diff(gaps, f"Mois {month} · {label}", _get(row, i), data[key], zero=key in ("kwh", "cost", "km"))


def _compare_tranches(gaps, rows, computed):
    sheet = {r[0]: r for r in rows[1:] if r and r[0] in SLOT_LABELS}
    for name, row, data in _pair(gaps, "Tranche", sheet, {t["tranche"]: t for t in computed}):
        _diff(gaps, f"Tranche {name} · kWh", _get(row, 1), data["kwh"], zero=True)
        _diff(gaps, f"Tranche {name} · Part", _get(row, 2), data["part"])


def _index_rows(gaps, label, rows):
    """Lignes du Sheet par ID ; les ID en double et les lignes sans ID faussent les formules : signalés."""
    indexed = {}
    for number, row in enumerate(rows[1:], start=2):
        row_id = _get(row, 0)
        if _empty(row_id):
            if not _empty(_get(row, 1)):
                gaps.append(f"{label} : ligne {number} sans ID dans le Sheet")
        elif str(row_id) in indexed:
            gaps.append(f"{label} {row_id} : ID en double dans le Sheet")
        else:
            indexed[str(row_id)] = row
    return indexed


def _wall(text):
    return datetime.fromisoformat(text) if text else None


def _compare_date(gaps, label, sheet, computed):
    wall = _wall(computed)
    if _is_number(sheet) and wall:
        if abs((_serial_to_wall(sheet) - wall).total_seconds()) <= DATE_TOLERANCE:
            return
    elif _empty(sheet) and not wall:
        return
    shown = _serial_to_wall(sheet).isoformat() if _is_number(sheet) else _show(sheet)
    gaps.append(f"{label} : Sheet {shown}, SQLite {_show(computed)}")


def _compare_table(gaps, label, rows, table, skip=(), zero=(), duration=None):
    computed = {r[0]: r for r in table["rows"]}
    for row_id, row, data in _pair(gaps, label, _index_rows(gaps, label, rows), computed):
        for i in range(1, len(table["headers"])):
            name = f"{label} {row_id} · {table['headers'][i]}"
            if i in skip:
                continue
            if i in (1, 2):
                _compare_date(gaps, name, _get(row, i), data[i])
            elif i == duration:
                # le Sheet compte en heure murale : les nuits de changement d'heure diffèrent de la durée réelle
                start, end = _wall(data[1]), _wall(data[2])
                hours = (end - start).total_seconds() / 3600 if start and end else ""
                _diff(gaps, name, _get(row, i), hours, DURATION_TOLERANCE)
            else:
                _diff(gaps, name, _get(row, i), data[i], zero=i in zero)


def _compare_colors(gaps, rows, computed):
    sheet = colors_from_rows(rows[1:])
    for day, a, b in _pair(gaps, "Couleur du", sheet, {c["day"]: c["color"] for c in computed}):
        _diff(gaps, f"Couleur du {day}", a, b)


def _compare_settings(gaps, raw, computed):
    rows = raw.get("settings", [])
    expected = [("Début heures creuses", computed["hc_hours"][0]), ("Fin heures creuses", computed["hc_hours"][1]),
                ("Coefficient pertes", computed["loss_coef"])]
    for i, (label, value) in enumerate(expected):
        _diff(gaps, label, _get(rows[i], 0) if i < len(rows) else "", value)
    sheet = {serial_to_day(r[0]): r[1:7] for r in raw.get("tempo_grid", [])
             if len(r) >= 7 and all(_is_number(v) for v in r[:7])}
    grid = {p["since"]: p["bleu"] + p["blanc"] + p["rouge"] for p in computed["tempo_prices"]}
    for since, a, b in _pair(gaps, "Grille du", sheet, grid):
        for name, x, y in zip(SLOT_LABELS, a, b):
            _diff(gaps, f"Grille du {since} · {name}", x, y)


def compare(raw, computed):
    """Écarts lisibles entre les plages de RANGES et engine.compute() ; liste vide si tout concorde."""
    gaps = []
    _compare_kpi(gaps, raw.get("kpi", []), computed["kpi"])
    _compare_months(gaps, raw.get("months", []), computed["months"])
    _compare_tranches(gaps, raw.get("tranches", []), computed["tranches"])
    _compare_table(gaps, "Recharge", raw.get("charges", []), computed["charges"], skip=(NOTE_COLUMN,),
                   zero=SLOT_COLUMNS, duration=DURATION_COLUMN)
    _compare_table(gaps, "Trajet", raw.get("trips", []), computed["trips"])
    _compare_colors(gaps, raw.get("colors", []), computed["colors"])
    _compare_settings(gaps, raw, computed)
    return gaps
