"""Synchro avec SQLite : faux Sheet, base psacc temporaire, aucune requête réseau."""
import json
import os
import sqlite3
import sys
import tempfile
import types
import unittest
from datetime import timedelta
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "brands", "stellantis", "sync"))
sys.path.insert(0, os.path.join(ROOT, "tests"))
try:
    from google.auth.transport.requests import AuthorizedSession  # noqa: F401  pylint: disable=unused-import
    from google.oauth2 import service_account  # noqa: F401  pylint: disable=unused-import
except ImportError:  # bibliothèques Google absentes de l'hôte : faux modules, jamais appelés
    for name in ("google", "google.auth", "google.auth.transport", "google.auth.transport.requests",
                 "google.oauth2", "google.oauth2.service_account"):
        sys.modules[name] = types.ModuleType(name)
        parent, _, child = name.rpartition(".")
        if parent:
            setattr(sys.modules[parent], child, sys.modules[name])
    sys.modules["google.auth.transport.requests"].AuthorizedSession = object

import psacc_sheets_sync as sync  # noqa: E402  pylint: disable=wrong-import-position
from core import engine, sheet, store  # noqa: E402  pylint: disable=wrong-import-position
from test_sheet import raw_from_computed, serial  # noqa: E402  pylint: disable=wrong-import-position

VIN = "VF0000000000TEST1"
LOG = "psacc-sheets-sync"


class FakeSheets:
    def __init__(self):
        self.colors, self.charges, self.trips = [], [], []
        self.writes, self.compared = [], 0
        self.full = None  # plages de core.sheet.RANGES

    def __call__(self, *_):
        return self

    def grid(self):
        return {tab: {"sheetId": i, "gridProperties": {"rowCount": 1000}}
                for i, tab in enumerate(("Couleurs Tempo", "Recharges", "Trajets"))}

    def read(self, ranges):
        if ranges == list(sheet.RANGES.values()):
            self.compared += 1
            raw = self.full() if self.full else {}
            return [raw.get(name, []) for name in sheet.RANGES]
        return [self.colors, self.charges, self.trips]

    def structure(self, reqs):
        self.writes += reqs

    def write(self, data):
        self.writes += data


def fake_tempo(_api, start_day, _today):
    return {start_day + timedelta(days=i): "BLEU" for i in range(10)}


class SyncTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name
        self.db = os.path.join(self.tmp, "db", "ev.db")
        self.make_psacc()
        self.sheets = FakeSheets()
        for target, value in (("Sheets", self.sheets), ("fetch_tempo", fake_tempo)):
            patcher = mock.patch.object(sync, target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.cfg = {"config_dir": self.tmp, "credentials": "-", "spreadsheet_id": "-", "vin": None,
                    "tempo_api": "-", "db_path": self.db, "loss": 1.15}

    def make_psacc(self):
        with open(os.path.join(self.tmp, "cars.json"), "w", encoding="utf-8") as f:
            json.dump([{"vin": VIN, "battery_power": 46, "label": "e-208"}], f)
        with open(os.path.join(self.tmp, "config.json"), "w", encoding="utf-8") as f:
            f.write("{}")
        conn = sqlite3.connect(os.path.join(self.tmp, "info.db"))
        conn.executescript("""
            CREATE TABLE battery (VIN, start_at, stop_at, start_level, end_level, kw, mileage);
            CREATE TABLE battery_curve (VIN, start_at, date, level);
            CREATE TABLE position (VIN, Timestamp, mileage, level);""")
        conn.execute("INSERT INTO battery VALUES (?, '2026-10-01 20:00:00+00:00', '2026-10-02 00:00:00+00:00', "
                     "20, 60, 18.4, 1000)", (VIN,))
        conn.executemany("INSERT INTO position VALUES (?, ?, ?, ?)", [
            (VIN, "2026-10-02 07:00:00+00:00", 1000, 60), (VIN, "2026-10-02 07:20:00+00:00", 1010, 57),
            (VIN, "2026-10-02 12:00:00+00:00", 1010, 57)])
        conn.commit()
        conn.close()

    def load(self):
        conn = store.open_db(self.db)
        try:
            vehicle = conn.execute("SELECT id FROM vehicles WHERE key=?", (VIN,)).fetchone()[0]
            return store.load_charges(conn, vehicle), store.load_trips(conn, vehicle), store.load_colors(conn)
        finally:
            conn.close()

    def written_ids(self):
        return {d["values"][0][0] for d in self.sheets.writes}

    def computed(self):
        return engine.compute(*self.load(), 1.15)

    def test_both_written(self):
        sync.run_once(self.cfg, False)
        charges, trips, colors = self.load()
        self.assertEqual(charges, [{
            "id": "C-20261001T200000Z", "start_at": "2026-10-01T20:00:00Z", "end_at": "2026-10-02T00:00:00Z",
            "start_level": 20, "end_level": 60, "kwh": 18.4, "mileage": 1000, "slots": [18.4, 0, 0, 0, 0, 0],
            "source": "psacc", "manual": False}])
        self.assertEqual(trips, [{
            "id": "T-20261002T070000Z", "start_at": "2026-10-02T07:00:00Z", "end_at": "2026-10-02T07:20:00Z",
            "distance": 10, "kwh": 1.38, "kwh_100": 13.8, "mileage": 1010, "manual": False}])
        self.assertEqual(colors["2026-10-01"], "BLEU")
        self.assertIn("C-20261001T200000Z", self.written_ids())
        self.assertIn("T-20261002T070000Z", self.written_ids())
        self.assertEqual(self.sheets.compared, 0)  # ce passage a écrit : comparaison au suivant
        # 18,4 x 0,1356 x 1,15
        self.assertAlmostEqual(self.computed()["kpi"][0]["value"], 2.869296, places=9)

    def test_compare_after_quiet_pass(self):
        with mock.patch.object(sync, "plan_tab", return_value=([], {}, 0, [])), self.assertLogs(LOG) as logs:
            self.sheets.full = lambda: raw_from_computed(self.computed())
            sync.run_once(self.cfg, False)
        self.assertEqual(self.sheets.compared, 1)
        self.assertTrue(any("SQLite = Sheet : 1 recharge(s), 1 trajet(s)" in line for line in logs.output))

    def test_sqlite_error_does_not_block_sheet(self):
        for broken in ("open_db", "upsert_trips"):
            self.sheets.writes = []
            with mock.patch.object(sync.store, broken, side_effect=sqlite3.OperationalError("disque plein")), \
                    self.assertLogs(LOG, "ERROR"):
                sync.run_once(self.cfg, False)
            self.assertIn("C-20261001T200000Z", self.written_ids())

    def test_disabled(self):
        sync.run_once(self.cfg, True)
        self.assertFalse(os.path.exists(self.db))
        sync.run_once(dict(self.cfg, db_path=""), False)
        self.assertFalse(os.path.exists(self.db))
        self.assertIn("C-20261001T200000Z", self.written_ids())

    def test_history_and_manual_entries(self):
        old, manual = serial("2025-09-01T22:00:00"), serial("2026-09-15T12:00:00")
        self.sheets.charges = [["C-20250901T200000Z", old, "", 10, 50, 18, 500, 18],
                               ["M-1", manual, "", 10, 50, 9, 900]]
        self.sheets.colors = [[serial("2025-09-01"), "BLANC"]]
        sync.run_once(self.cfg, False)
        charges, _, colors = self.load()
        self.assertEqual([c["id"] for c in charges], ["C-20250901T200000Z", "M-1", "C-20261001T200000Z"])
        self.assertEqual(colors["2025-09-01"], "BLANC")
        self.sheets.charges = self.sheets.charges[:1]  # saisie supprimée du Sheet
        sync.run_once(self.cfg, False)
        self.assertEqual([c["id"] for c in self.load()[0]], ["C-20250901T200000Z", "C-20261001T200000Z"])

    def test_empty_tab_keeps_manual_entries(self):
        self.sheets.charges = [["M-1", serial("2026-09-15T12:00:00"), "", 10, 50, 9, 900]]
        sync.run_once(self.cfg, False)
        self.sheets.charges = []
        sync.run_once(self.cfg, False)
        self.assertIn("M-1", [c["id"] for c in self.load()[0]])

    def test_overlapping_trip_kept_but_not_counted(self):
        self.sheets.trips = [["M-1", serial("2026-10-02T09:00:00"), serial("2026-10-02T09:20:00"), 11]]
        sync.run_once(self.cfg, False)
        self.assertNotIn("T-20261002T070000Z", self.written_ids())
        self.assertEqual([t["id"] for t in self.load()[1]], ["M-1", "T-20261002T070000Z"])
        self.assertEqual([r[0] for r in self.computed()["trips"]["rows"]], ["M-1"])

    def run_main(self):
        env = {"SPREADSHEET_ID": "-", "PSACC_CONFIG_DIR": self.tmp, "DB_PATH": self.db}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(sys, "argv", ["sync", "--compare"]), \
                mock.patch.object(sync.logging, "basicConfig"), self.assertRaises(SystemExit) as ctx:
            sync.main()
        return ctx.exception.code

    def test_compare_option(self):
        self.sheets.full = lambda: raw_from_computed(self.computed())
        with self.assertLogs(LOG):
            self.assertEqual(self.run_main(), 0)
        self.sheets.full = None
        with self.assertLogs(LOG, "WARNING"):
            self.assertEqual(self.run_main(), 1)
        self.assertEqual(self.sheets.writes, [])
        with mock.patch.object(sync.store, "open_db", side_effect=sqlite3.OperationalError("verrou")), \
                self.assertLogs(LOG, "ERROR"):
            self.assertEqual(self.run_main(), 1)
        self.assertEqual(self.sheets.writes, [])


if __name__ == "__main__":
    unittest.main()
