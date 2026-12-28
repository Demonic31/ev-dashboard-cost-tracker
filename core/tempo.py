"""Règles Tempo et grille tarifaire EDF. Heures creuses 22h -> 6h, jour Tempo de 6h à 6h, heure de Paris."""
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

PARIS = ZoneInfo("Europe/Paris")
UTC = timezone.utc
HC_START, HC_END = 22, 6
COLORS = ("BLEU", "BLANC", "ROUGE")
SLOTS = [(c, s) for c in COLORS for s in ("HC", "HP")]  # même ordre que les colonnes H:M du Sheet
SLOT_LABELS = ["Bleu HC", "Bleu HP", "Blanc HC", "Blanc HP", "Rouge HC", "Rouge HP"]
# Prix TTC du kWh par date d'effet, du plus ancien au plus récent, dans l'ordre de SLOTS.
# À mettre à jour en même temps que l'onglet Paramètres du Sheet.
TEMPO_PRICES = [
    ("2025-08-01", (0.1232, 0.1494, 0.1391, 0.1730, 0.1460, 0.6468)),
    ("2026-02-01", (0.1325, 0.1612, 0.1499, 0.1871, 0.1575, 0.7060)),
    ("2026-08-01", (0.1356, 0.1654, 0.1536, 0.1921, 0.1615, 0.7295)),
]


def parse_utc(text):
    """Date ISO avec « Z » ou décalage -> datetime aware UTC ; une date sans fuseau est refusée."""
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        raise ValueError(f"date sans fuseau : {text}")
    return dt.astimezone(UTC)


def iso_utc(dt):
    """Forme de stockage, à la seconde : triable et comparable comme du texte."""
    if dt.tzinfo is None:
        raise ValueError("date sans fuseau")
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def paris(text):
    return parse_utc(text).astimezone(PARIS)


def tempo_day(dt):
    """Jour Tempo d'un instant : date de (heure murale de Paris - 6 h), comme INT(B-6/24) dans le Sheet."""
    return (dt.astimezone(PARIS).replace(tzinfo=None) - timedelta(hours=HC_END)).date().isoformat()


def is_hc(dt):
    hour = dt.astimezone(PARIS).hour
    return hour >= HC_START or hour < HC_END


def prices_at(day, grid=TEMPO_PRICES):
    """Tarifs en vigueur ce jour-là (AAAA-MM-JJ), None avant la première date d'effet."""
    found = None
    for since, prices in grid:
        if since <= day:
            found = prices
    return found
