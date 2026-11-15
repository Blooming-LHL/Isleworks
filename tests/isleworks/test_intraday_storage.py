import tempfile
import unittest
from pathlib import Path

from isleworks.storage import Store
from isleworks.storage.intraday import IntradayConflict, IntradayOrderError, IntradayStore, PHASES


class IntradayStorageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.archive = Store(Path(self.tmp.name) / "run.sqlite3")
        self.store = IntradayStore(self.archive)
        self.run_id = "run-test"

    def tearDown(self):
        self.tmp.cleanup()

    def test_decisions_are_idempotent_and_context_bound(self):
        first = self.store.save_decision(self.run_id, 1, "request", "r1", "ctx-a", {"kind": "loan", "amount": 3})
        second = self.store.save_decision(self.run_id, 1, "request", "r1", "ctx-a", {"amount": 3, "kind": "loan"})
        self.assertEqual(first.committed_at, second.committed_at)
        self.assertEqual(self.store.decisions(self.run_id, 1, "request")[0].decision["amount"], 3)
        with self.assertRaises(IntradayConflict):
            self.store.save_decision(self.run_id, 1, "request", "r1", "ctx-b", {"kind": "loan", "amount": 3})
        with self.assertRaises(IntradayConflict):
            self.store.save_decision(self.run_id, 1, "request", "r1", "ctx-a", {"kind": "loan", "amount": 4})

    def test_phase_order_duplicate_and_expected_predecessor(self):
        payload = {"state": {"fish": 10}, "announcements": [], "events": []}
        first = self.store.save_phase(self.run_id, 1, "announcement", payload, before_hash="a", after_hash="b")
        retry = self.store.save_phase(self.run_id, 1, "announcement", payload, before_hash="a", after_hash="b")
        self.assertEqual(first.committed_at, retry.committed_at)
        with self.assertRaises(IntradayConflict):
            self.store.save_phase(self.run_id, 1, "announcement", {"state": {"fish": 9}}, before_hash="a", after_hash="b")
        with self.assertRaises(IntradayOrderError):
            self.store.save_phase(self.run_id, 1, "purchase", payload)
        self.store.save_phase(self.run_id, 1, "request", payload, expected_previous="announcement")
        with self.assertRaises(IntradayOrderError):
            self.store.save_phase(self.run_id, 1, "response", payload, expected_previous="announcement")

    def test_new_run_and_next_day_require_exact_boundaries(self):
        payload = {"state": {}, "announcements": [], "events": []}
        with self.assertRaises(IntradayOrderError):
            self.store.save_phase(self.run_id, 2, "announcement", payload)
        self.store.save_phase(self.run_id, 1, "announcement", payload)
        with self.assertRaises(IntradayOrderError):
            self.store.save_phase(self.run_id, 2, "announcement", payload)

    def test_recovery_crosses_day_boundary(self):
        payload = {"state": {}, "announcements": ["x"], "events": []}
        for phase in PHASES:
            self.store.save_phase(self.run_id, 1, phase, payload)
        recovery = self.store.recovery(self.run_id)
        self.assertEqual(recovery["next_day"], 2)
        self.assertEqual(recovery["next_phase"], "announcement")
        self.assertEqual(recovery["last"].phase, "day_commit")
        self.store.save_phase(self.run_id, 2, "announcement", payload)
        self.assertEqual(self.store.recovery(self.run_id)["next_phase"], "request")

    def test_corrupt_phase_payload_is_rejected_during_recovery(self):
        self.store.save_phase(self.run_id, 1, "announcement", {"state":{"fish":10}})
        with self.archive.connect() as db:
            db.execute("UPDATE intraday_phases SET payload=? WHERE run_id=?", ('{"state":{"fish":99}}', self.run_id))
        with self.assertRaises(IntradayConflict):
            self.store.recovery(self.run_id)

    def test_non_serializable_payload_is_rejected(self):
        with self.assertRaises(ValueError):
            self.store.save_phase(self.run_id, 1, "announcement", {"bad": float("nan")})


if __name__ == "__main__":
    unittest.main()
