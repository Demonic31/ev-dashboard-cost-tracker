"""Base SQLite des véhicules, recharges, trajets et couleurs Tempo. Dates en UTC, jours Tempo en AAAA-MM-JJ.

Les fonctions d'écriture n'ouvrent pas de transaction : l'appelant les regroupe avec transaction().
"""
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime

from core.tempo import COLORS, UTC, iso_utc

SCHEMA_VERSION = 1
SCHEMA = (
    """CREATE TABLE vehicles (
  id INTEGER PRIMARY KEY, key TEXT NOT NULL UNIQUE,  -- identifiant de la source : jamais journalisé
  brand TEXT NOT NULL, label TEXT, battery_kwh REAL)""",
    """CREATE TABLE charges (
  vehicle_id INTEGER NOT NULL REFERENCES vehicles(id), id TEXT NOT NULL,
  start_at TEXT NOT NULL, end_at TEXT, start_level REAL, end_level REAL, kwh REAL, mileage REAL,
  bleu_hc REAL NOT NULL DEFAULT 0, bleu_hp REAL NOT NULL DEFAULT 0, blanc_hc REAL NOT NULL DEFAULT 0,
  blanc_hp REAL NOT NULL DEFAULT 0, rouge_hc REAL NOT NULL DEFAULT 0, rouge_hp REAL NOT NULL DEFAULT 0,
  source TEXT, manual INTEGER NOT NULL DEFAULT 0, updated_at TEXT NOT NULL, PRIMARY KEY (vehicle_id, id))""",
    "CREATE INDEX charges_start ON charges(vehicle_id, start_at)",
    """CREATE TABLE trips (
  vehicle_id INTEGER NOT NULL REFERENCES vehicles(id), id TEXT NOT NULL,
  start_at TEXT NOT NULL, end_at TEXT, distance REAL, kwh REAL, kwh_100 REAL, mileage REAL,
  manual INTEGER NOT NULL DEFAULT 0, updated_at TEXT NOT NULL, PRIMARY KEY (vehicle_id, id))""",
    "CREATE INDEX trips_start ON trips(vehicle_id, start_at)",
    "CREATE TABLE tempo_days (day TEXT PRIMARY KEY, color TEXT NOT NULL CHECK (color IN ('BLEU','BLANC','ROUGE')))",
    # profils et préférences : prévus pour les réglages par utilisateur
    "CREATE TABLE profiles (id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE)",
    """CREATE TABLE preferences (profile_id INTEGER NOT NULL REFERENCES profiles(id), key TEXT NOT NULL,
  value TEXT NOT NULL, PRIMARY KEY (profile_id, key))""",
    "INSERT INTO profiles (id, name) VALUES (1, 'default')",
)
SLOT_COLUMNS = ("bleu_hc", "bleu_hp", "blanc_hc", "blanc_hp", "rouge_hc", "rouge_hp")
# Colonnes écrites par table, hors vehicle_id et updated_at ; seuls ces noms constants entrent dans les requêtes
COLUMNS = {
    "charges": ("id", "start_at", "end_at", "start_level", "end_level", "kwh", "mileage", *SLOT_COLUMNS,
                "source", "manual"),
    "trips": ("id", "start_at", "end_at", "distance", "kwh", "kwh_100", "mileage", "manual"),
}


def open_db(path):
    """Ouvre la base, en créant le schéma au premier usage."""
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    conn = sqlite3.connect(path, timeout=10, isolation_level=None)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version == 0:
            with transaction(conn):
                # relu sous verrou : un autre processus a pu créer le schéma entre-temps
                if conn.execute("PRAGMA user_version").fetchone()[0] == 0:
                    for statement in SCHEMA:
                        conn.execute(statement)
                    conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        elif version > SCHEMA_VERSION:
            raise RuntimeError(f"base {path} en version {version}, plus récente que ce programme "
                               f"(version {SCHEMA_VERSION}) : mettre à jour l'image")
    except BaseException:
        conn.close()
        raise
    return conn


@contextmanager
def transaction(conn):
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise


def ensure_vehicle(conn, key, brand, label, battery_kwh):
    conn.execute("INSERT INTO vehicles (key, brand, label, battery_kwh) VALUES (?, ?, ?, ?) "
                 "ON CONFLICT(key) DO UPDATE SET brand=excluded.brand, label=excluded.label, "
                 "battery_kwh=excluded.battery_kwh", (key, brand, label, battery_kwh))
    return conn.execute("SELECT id FROM vehicles WHERE key=?", (key,)).fetchone()[0]


def _values(table, row):
    if table == "charges":
        row = dict(row, **dict(zip(SLOT_COLUMNS, row["slots"])))
    return [int(row[c]) if c == "manual" else row[c] for c in COLUMNS[table]]


def _write(conn, table, vehicle_id, rows, update):
    """Insère les ID absents et, si `update`, met à jour ceux dont une valeur a changé."""
    columns = COLUMNS[table]
    select = f"SELECT {', '.join(columns)} FROM {table} WHERE vehicle_id=? AND id=?"
    insert = (f"INSERT INTO {table} (vehicle_id, updated_at, {', '.join(columns)}) "
              f"VALUES ({', '.join('?' * (len(columns) + 2))})")
    change = (f"UPDATE {table} SET updated_at=?, {', '.join(f'{c}=?' for c in columns)} "
              "WHERE vehicle_id=? AND id=?")
    now = iso_utc(datetime.now(UTC))
    stats = {"ajoutées": 0, "mises à jour": 0, "inchangées": 0}
    for row in rows:
        values = _values(table, row)
        old = conn.execute(select, (vehicle_id, row["id"])).fetchone()
        if old is None:
            conn.execute(insert, (vehicle_id, now, *values))
            stats["ajoutées"] += 1
        elif update and list(old) != values:
            conn.execute(change, (now, *values, vehicle_id, row["id"]))
            stats["mises à jour"] += 1
        else:
            stats["inchangées"] += 1
    return stats


def upsert_charges(conn, vehicle_id, rows):
    return _write(conn, "charges", vehicle_id, rows, update=True)


def upsert_trips(conn, vehicle_id, rows):
    return _write(conn, "trips", vehicle_id, rows, update=True)


def add_missing_charges(conn, vehicle_id, rows):
    return _write(conn, "charges", vehicle_id, rows, update=False)["ajoutées"]


def add_missing_trips(conn, vehicle_id, rows):
    return _write(conn, "trips", vehicle_id, rows, update=False)["ajoutées"]


def mirror_manual(conn, table, vehicle_id, rows):
    """Aligne les saisies manuelles de la base sur `rows`, qui doit les contenir TOUTES."""
    if table not in COLUMNS:
        raise ValueError(f"table inconnue : {table}")
    stats = _write(conn, table, vehicle_id, rows, update=True)
    kept = {row["id"] for row in rows}
    stored = conn.execute(f"SELECT id FROM {table} WHERE vehicle_id=? AND manual=1", (vehicle_id,)).fetchall()
    gone = [r["id"] for r in stored if r["id"] not in kept]
    conn.executemany(f"DELETE FROM {table} WHERE vehicle_id=? AND id=?", [(vehicle_id, i) for i in gone])
    stats["supprimées"] = len(gone)
    return stats


def set_colors(conn, colors):
    conn.executemany("INSERT INTO tempo_days (day, color) VALUES (?, ?) "
                     "ON CONFLICT(day) DO UPDATE SET color=excluded.color",
                     [(day, color) for day, color in colors.items() if color in COLORS])


def _load(conn, table, vehicle_id):
    rows = conn.execute(f"SELECT {', '.join(COLUMNS[table])} FROM {table} WHERE vehicle_id=? ORDER BY start_at, id",
                        (vehicle_id,)).fetchall()
    return [dict(r) | {"manual": bool(r["manual"])} for r in rows]


def load_charges(conn, vehicle_id):
    charges = _load(conn, "charges", vehicle_id)
    for charge in charges:
        charge["slots"] = [charge.pop(c) for c in SLOT_COLUMNS]
    return charges


def load_trips(conn, vehicle_id):
    return _load(conn, "trips", vehicle_id)


def load_colors(conn):
    return {r["day"]: r["color"] for r in conn.execute("SELECT day, color FROM tempo_days ORDER BY day")}
