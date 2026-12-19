import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import usage_meter


class UsageMeterIdempotencyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.db = self.root / "ledger.sqlite3"
        self.rates = self.root / "pricing.json"
        self.rates.write_text(json.dumps({"rates": []}), encoding="utf-8")
        self.event = {
            "event_id": usage_meter.event_id_for_action("sample", "turn-1", "tool", "tool-1"),
            "project_id": "sample", "response_id": "turn-1", "action_id": "tool-1",
            "action_type": "tool", "agent": "Vishnu", "provider": "host-tools",
            "model": "read_file", "rate_key": "not_applicable",
            "timestamp_utc": "2026-12-12T12:00:00Z", "usage_status": "not_applicable",
        }

    def test_replayed_action_with_new_observation_time_is_deduplicated(self):
        self.assertEqual(usage_meter.record_event(dict(self.event), self.db, self.rates)["status"], "recorded")
        replay = dict(self.event, timestamp_utc="2026-12-12T12:00:05Z")
        self.assertEqual(usage_meter.record_event(replay, self.db, self.rates)["status"], "duplicate_ignored")
        db = usage_meter.connect(self.db)
        try:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM usage_events").fetchone()[0], 1)
        finally:
            db.close()
        self.assertEqual(usage_meter.verify_ledger(self.db)["status"], "verified")

    def test_reused_action_id_with_changed_metadata_is_rejected(self):
        usage_meter.record_event(dict(self.event), self.db, self.rates)
        changed = dict(self.event, model="different_tool")
        with self.assertRaises(ValueError):
            usage_meter.record_event(changed, self.db, self.rates)

    def test_tool_events_do_not_need_to_read_pricing_registry(self):
        missing_rates = self.root / "not-configured.json"
        result = usage_meter.record_event(dict(self.event), self.db, missing_rates)
        self.assertEqual(result["status"], "recorded")

    def test_unavailable_model_usage_does_not_need_to_read_pricing_registry(self):
        missing_rates = self.root / "not-configured.json"
        event = {
            "event_id": usage_meter.event_id_for_action("sample", "turn-1", "model", "request-1"),
            "project_id": "sample", "response_id": "turn-1", "action_id": "request-1",
            "action_type": "model", "agent": "Brahma", "provider": "host-models",
            "model": "selected-model", "rate_key": "standard",
            "timestamp_utc": "2026-12-12T12:01:00Z", "usage_status": "unavailable",
            "input_tokens": None, "cached_input_tokens": None, "output_tokens": None,
        }
        result = usage_meter.record_event(event, self.db, missing_rates)
        self.assertEqual(result["status"], "recorded")
        self.assertIsNone(result["known_cost_usd"])

    def test_versioned_ledger_missing_required_column_fails_closed(self):
        broken = self.root / "broken.sqlite3"
        db = sqlite3.connect(broken)
        db.execute("CREATE TABLE usage_events (sequence INTEGER PRIMARY KEY)")
        db.execute("PRAGMA user_version=2")
        db.commit()
        db.close()
        with self.assertRaises(sqlite3.DatabaseError):
            usage_meter.connect(broken)


if __name__ == "__main__":
    unittest.main()
