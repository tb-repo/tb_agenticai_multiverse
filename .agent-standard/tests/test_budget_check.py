import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import budget_check
import usage_meter


class BudgetCheckTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name)
        self.ledger = self.path / "ledger.sqlite3"
        self.rates = self.path / "pricing.json"
        self.config = self.path / "budgets.json"
        self.state = self.path / "alerts.sqlite3"
        self.rates.write_text('{"rates": []}', encoding="utf-8")
        self.config.write_text(json.dumps({"version": 1, "projects": {
            "sample": {"budget_usd": "10.00", "window_hours": 1000,
                       "alert_thresholds_usd": ["5.00"], "alert_cooldown_hours": 24}
        }}), encoding="utf-8")
        usage_meter.connect(self.ledger).close()
        self.now = datetime(2026, 12, 12, 12, tzinfo=timezone.utc)

    def event(self, event_id, when, cost=None, usage_status="complete"):
        event = {"event_id": event_id, "project_id": "sample", "response_id": "response-1",
                 "action_id": event_id, "action_type": "model", "agent": "Brahma",
                 "provider": "example", "model": "example-model", "rate_key": "standard",
                 "timestamp_utc": when.isoformat().replace("+00:00", "Z"), "usage_status": usage_status}
        if usage_status == "complete":
            event.update({"input_tokens": 10, "cached_input_tokens": 0, "output_tokens": 2})
        if cost is not None:
            event["provider_reported_cost_usd"] = cost
        usage_meter.record_event(event, self.ledger, self.rates)

    def check(self, expected=1, now=None):
        return budget_check.check("sample", self.config, self.ledger, now or self.now,
                                  expected_actions=expected, state_path=self.state)

    def test_distinguishes_capture_and_cost_coverage(self):
        self.event("known", self.now - timedelta(minutes=1), "6.00")
        report = self.check(expected=1)
        self.assertEqual(report["capture_coverage"], "complete")
        self.assertEqual(report["cost_coverage"], "complete")
        self.assertEqual(report["coverage_status"], "complete")
        self.assertEqual(report["status"], "alert_threshold_reached")
        self.assertEqual(len(report["alerts"]), 1)

    def test_unverifiable_and_mismatched_capture_are_not_complete(self):
        self.event("known", self.now - timedelta(minutes=1), "1.00")
        self.assertEqual(self.check(expected=None)["capture_coverage"], "not_verifiable_without_expected_action_count")
        mismatch = self.check(expected=2)
        self.assertEqual(mismatch["coverage_status"], "incomplete")
        self.assertEqual(mismatch["status"], "budget_unverified")

    def test_unknown_cost_is_not_treated_as_zero(self):
        self.event("unknown", self.now - timedelta(minutes=1), usage_status="unavailable")
        report = self.check(expected=1)
        self.assertEqual(report["known_spend_usd"], "0")
        self.assertEqual(report["unknown_cost_actions"], 1)
        self.assertEqual(report["cost_coverage"], "incomplete")
        self.assertEqual(report["coverage_status"], "incomplete")

    def test_alerts_are_suppressed_during_cooldown_then_remind(self):
        self.event("known", self.now - timedelta(minutes=1), "6.00")
        self.assertEqual(len(self.check()["alerts"]), 1)
        self.assertEqual(self.check(now=self.now + timedelta(hours=1))["alerts"], [])
        self.assertEqual(len(self.check(now=self.now + timedelta(hours=25))["alerts"]), 1)

    def test_rolling_window_excludes_old_spend(self):
        self.event("old", self.now - timedelta(hours=25), "9.00")
        config = json.loads(self.config.read_text(encoding="utf-8"))
        config["projects"]["sample"]["window_hours"] = 24
        self.config.write_text(json.dumps(config), encoding="utf-8")
        report = self.check(expected=0)
        self.assertEqual(report["action_count"], 0)
        self.assertEqual(report["capture_coverage"], "complete")
        self.assertEqual(report["cost_coverage"], "complete")

    def test_ledger_migration_drops_only_derived_month_aggregate(self):
        self.event("known", self.now - timedelta(minutes=1), "1.00")
        db = usage_meter.connect(self.ledger)
        db.execute("CREATE TABLE project_month_totals (project_id TEXT, month_utc TEXT, known_cost_usd TEXT)")
        db.execute("INSERT INTO project_month_totals VALUES ('sample','2026-12','1.00')")
        db.execute("PRAGMA user_version=1")
        db.commit()
        db.close()
        migrated = usage_meter.connect(self.ledger)
        self.assertEqual(migrated.execute("SELECT COUNT(*) FROM usage_events").fetchone()[0], 1)
        self.assertIsNone(migrated.execute("SELECT name FROM sqlite_master WHERE name='project_month_totals'").fetchone())
        self.assertEqual(migrated.execute("PRAGMA user_version").fetchone()[0], 2)
        migrated.close()
        self.assertEqual(usage_meter.verify_ledger(self.ledger)["status"], "verified")


if __name__ == "__main__":
    unittest.main()
