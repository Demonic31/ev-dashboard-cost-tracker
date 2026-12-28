"""Base SQLite : schéma, upsert, reprise et miroir des saisies manuelles."""
import os
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from core import store  # noqa: E402  pylint: disable=wrong-import-position


def charge(cid="C-1", kwh=10.0, manual=False):
    return {"id": cid, "start_at": "2026-10-01T20:00:00Z", "end_at": None, "start_level": 20, "end_level": 40,
            "kwh": kwh, "mileage": None, "slots": [10.0, 0, 0, 0, 0, 0], "source": "psacc", "manual": manual}


def trip(tid="T-1", manual=False):
    return {"id": tid, "start_at": "2026-10-01T08:00:00Z", "end_at": "2026-10-01T09:00:00Z", "distance": 12.5,
            "kwh": None, "kwh_100": None, "mileage": 1000, "manual": manual}


class StoreTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = os.path.join(tmp.name, "sub", "ev.db")
        self.conn = store.open_db(self.path)
        self.addCleanup(lambda: self.conn.close())
        self.vehicle = store.ensure_vehicle(self.conn, "VF0000000000TEST1", "stellantis", "e-208", 46)

    def updated_at(self):
        return self.conn.execute("SELECT updated_at FROM charges").fetchone()[0]

    def test_reopen(self):
        store.upsert_charges(self.conn, self.vehicle, [charge()])
        store.upsert_trips(self.conn, self.vehicle, [trip()])
        store.set_colors(self.conn, {"2026-10-01": "BLEU", "2026-10-02": "VERT"})
        self.conn.close()
        self.conn = store.open_db(self.path)
        self.assertEqual(store.load_charges(self.conn, self.vehicle), [charge()])
        self.assertEqual(store.load_trips(self.conn, self.vehicle), [trip()])
        self.assertEqual(store.load_colors(self.conn), {"2026-10-01": "BLEU"})
        self.assertEqual(store.ensure_vehicle(self.conn, "VF0000000000TEST1", "stellantis", "e-208", 51), self.vehicle)

    def test_newer_version_refused(self):
        self.conn.execute("PRAGMA user_version = 2")
        with self.assertRaisesRegex(RuntimeError, "plus récente"):
            store.open_db(self.path)

    def test_upsert(self):
        self.assertEqual(store.upsert_charges(self.conn, self.vehicle, [charge()])["ajoutées"], 1)
        self.conn.execute("UPDATE charges SET updated_at='avant'")
        self.assertEqual(store.upsert_charges(self.conn, self.vehicle, [charge()])["inchangées"], 1)
        self.assertEqual(self.updated_at(), "avant")
        self.assertEqual(store.upsert_charges(self.conn, self.vehicle, [charge(kwh=11)])["mises à jour"], 1)
        self.assertNotEqual(self.updated_at(), "avant")

    def test_add_missing(self):
        store.upsert_charges(self.conn, self.vehicle, [charge()])
        added = store.add_missing_charges(self.conn, self.vehicle, [charge(kwh=99), charge("C-2")])
        self.assertEqual(added, 1)
        self.assertEqual([c["kwh"] for c in store.load_charges(self.conn, self.vehicle)], [10, 10])
        self.assertEqual(store.add_missing_trips(self.conn, self.vehicle, [trip(), trip()]), 1)

    def test_mirror_manual(self):
        other = store.ensure_vehicle(self.conn, "VF0000000000TEST2", "stellantis", None, 46)
        store.upsert_charges(self.conn, self.vehicle, [charge(), charge("M-1", manual=True),
                                                       charge("M-2", manual=True)])
        store.upsert_charges(self.conn, other, [charge("M-2", manual=True)])
        stats = store.mirror_manual(self.conn, "charges", self.vehicle,
                                    [charge("M-1", kwh=12, manual=True), charge("M-3", manual=True)])
        self.assertEqual((stats["ajoutées"], stats["mises à jour"], stats["supprimées"]), (1, 1, 1))
        self.assertEqual([c["id"] for c in store.load_charges(self.conn, self.vehicle)], ["C-1", "M-1", "M-3"])
        self.assertEqual([c["id"] for c in store.load_charges(self.conn, other)], ["M-2"])
        with self.assertRaises(ValueError):
            store.mirror_manual(self.conn, "vehicles", self.vehicle, [])

    def test_transaction_rollback(self):
        with self.assertRaises(sqlite3.IntegrityError):
            with store.transaction(self.conn):
                store.upsert_charges(self.conn, self.vehicle, [charge()])
                store.upsert_charges(self.conn, 999, [charge("C-2")])
        self.assertEqual(store.load_charges(self.conn, self.vehicle), [])

    def test_same_id_on_two_vehicles(self):
        other = store.ensure_vehicle(self.conn, "VF0000000000TEST2", "stellantis", None, 46)
        for vehicle in (self.vehicle, other):
            self.assertEqual(store.upsert_charges(self.conn, vehicle, [charge()])["ajoutées"], 1)


if __name__ == "__main__":
    unittest.main()
