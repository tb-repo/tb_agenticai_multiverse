#!/usr/bin/env python3
"""Compare locally recorded project spend with configurable budgets, without AI calls."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sqlite3
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from usage_meter import DEFAULT_DB, connect


DEFAULT_BUDGETS = Path(__file__).resolve().parent / "budgets.json"
DEFAULT_STATE_DB = Path(__file__).resolve().parent / "budget-alert-state.sqlite3"


def money(value: Any, label: str) -> Decimal:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]+(?:\.[0-9]{1,2})?", value):
        raise ValueError(f"{label} must be a non-negative decimal string with at most two decimals")
    try:
        return Decimal(value)
    except InvalidOperation as exc:
        raise ValueError(f"invalid {label}") from exc


def _emit_alerts(project_id: str, candidates: list[tuple[str, str]], cooldown_hours: int,
                 state_path: Path, now: dt.datetime) -> list[str]:
    state_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(state_path, timeout=30)
    emitted = []
    try:
        conn.execute("CREATE TABLE IF NOT EXISTS sent_alerts (project_id TEXT NOT NULL, alert_key TEXT NOT NULL, last_sent_utc TEXT NOT NULL, PRIMARY KEY(project_id, alert_key))")
        cutoff = now - dt.timedelta(hours=cooldown_hours)
        conn.execute("BEGIN IMMEDIATE")
        for key, message in candidates:
            prior = conn.execute("SELECT last_sent_utc FROM sent_alerts WHERE project_id=? AND alert_key=?", (project_id, key)).fetchone()
            if prior and dt.datetime.fromisoformat(prior[0].replace("Z", "+00:00")) > cutoff:
                continue
            stamp = now.isoformat().replace("+00:00", "Z")
            conn.execute("INSERT INTO sent_alerts VALUES (?,?,?) ON CONFLICT(project_id,alert_key) DO UPDATE SET last_sent_utc=excluded.last_sent_utc", (project_id, key, stamp))
            emitted.append(message)
        conn.commit()
        return emitted
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def check(project_id: str, config_path: Path, db_path: Path, now: dt.datetime | None = None,
          expected_actions: int | None = None, state_path: Path = DEFAULT_STATE_DB) -> dict[str, Any]:
    config = json.loads(config_path.read_text(encoding="utf-8"))
    if not isinstance(config, dict) or set(config) != {"version", "projects"} or config.get("version") != 1 or not isinstance(config.get("projects"), dict):
        raise ValueError("budget config must match budgets.schema.json version 1")
    project = config["projects"].get(project_id)
    if not isinstance(project, dict):
        raise ValueError(f"no budget configured for project {project_id!r}")
    if set(project) != {"budget_usd", "window_hours", "alert_thresholds_usd", "alert_cooldown_hours"}:
        raise ValueError("project budget entry must contain budget_usd, window_hours, alert_thresholds_usd, and alert_cooldown_hours")
    budget = money(project.get("budget_usd"), "budget_usd")
    hours = project.get("window_hours")
    if not isinstance(hours, int) or isinstance(hours, bool) or hours < 1:
        raise ValueError("window_hours must be a positive integer")
    cooldown = project.get("alert_cooldown_hours")
    if not isinstance(cooldown, int) or isinstance(cooldown, bool) or cooldown < 1:
        raise ValueError("alert_cooldown_hours must be a positive integer")
    if expected_actions is not None and (not isinstance(expected_actions, int) or isinstance(expected_actions, bool) or expected_actions < 0):
        raise ValueError("expected_actions must be a non-negative integer")
    thresholds = project.get("alert_thresholds_usd", [])
    if not isinstance(thresholds, list):
        raise ValueError("alert_thresholds_usd must be a list")
    thresholds = sorted({money(item, "alert threshold") for item in thresholds})
    moment = (now or dt.datetime.now(dt.timezone.utc)).astimezone(dt.timezone.utc)
    start = (moment - dt.timedelta(hours=hours)).isoformat().replace("+00:00", "Z")
    end = moment.isoformat().replace("+00:00", "Z")
    db = connect(db_path)
    try:
        rows = db.execute("SELECT known_cost_usd,input_tokens,output_tokens,action_type,usage_status FROM usage_events WHERE project_id=? AND timestamp_utc>=? AND timestamp_utc<?", (project_id, start, end)).fetchall()
    finally:
        db.close()
    known = sum((Decimal(row[0]) for row in rows if row[0] is not None), Decimal(0))
    unknown = sum(1 for row in rows if row[0] is None)
    used_pct = (known / budget * 100) if budget else (Decimal(100) if known else Decimal(0))
    candidates = [(f"threshold:{hours}h:{threshold:.2f}", f"Spend reached configured alert threshold ${threshold:.2f} USD") for threshold in thresholds if known >= threshold]
    over = known >= budget
    if over:
        candidates.append((f"budget:{hours}h:{budget:.2f}", f"Spend reached or exceeded configured budget ${budget:.2f} USD"))
    alerts = _emit_alerts(project_id, candidates, cooldown, state_path, moment)
    capture_coverage = (("complete" if expected_actions == len(rows) else "incomplete")
                        if expected_actions is not None else "not_verifiable_without_expected_action_count")
    cost_coverage = ("complete" if expected_actions == 0 else "unknown") if not rows else ("incomplete" if unknown else "complete")
    coverage_status = "complete" if capture_coverage == "complete" and cost_coverage == "complete" else "incomplete"
    return {"project_id": project_id, "window_hours": hours, "from_utc": start, "to_utc_exclusive": end,
        "budget_usd": str(budget), "known_spend_usd": str(known), "budget_used_percent": str(used_pct.quantize(Decimal('0.01'))),
        "remaining_usd": str(max(Decimal(0), budget-known)), "action_count": len(rows), "unknown_cost_actions": unknown,
        "expected_action_count": expected_actions, "capture_coverage": capture_coverage,
        "cost_coverage": cost_coverage, "coverage_status": coverage_status,
        "status": ("budget_reached" if over else
                   "budget_unverified" if coverage_status != "complete" else
                   "alert_threshold_reached" if candidates else "within_budget"),
        "alerts": alerts, "alerts_suppressed_by_cooldown": len(candidates) - len(alerts),
        "note": "Alerts are deduplicated for the configured cooldown. This command reports when run; schedule or connect its JSON output to a notification service for push alerts. It does not block provider calls."}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-id", required=True)
    parser.add_argument("--config", type=Path, default=DEFAULT_BUDGETS)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--state-db", type=Path, default=DEFAULT_STATE_DB)
    parser.add_argument("--expected-actions", type=int, help="authoritative action count from the adapter for this exact rolling window")
    args = parser.parse_args()
    try:
        result = check(args.project_id, args.config, args.db, expected_actions=args.expected_actions, state_path=args.state_db)
    except (ValueError, OSError, json.JSONDecodeError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2))
    return 2 if result["status"] == "budget_reached" else (1 if result["coverage_status"] != "complete" else 0)


if __name__ == "__main__":
    raise SystemExit(main())
