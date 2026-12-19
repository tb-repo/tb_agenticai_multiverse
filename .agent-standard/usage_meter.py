#!/usr/bin/env python3
"""Record provider usage and report per-response/project costs.

Adapters must submit one event for every model request and metered tool action.
No prompts, completions, or other user content are stored by this utility.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sqlite3
import sys
import hashlib
import re
from urllib.parse import urlparse
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parent
DEFAULT_DB = ROOT / "usage-ledger.sqlite3"
DEFAULT_RATES = ROOT / "pricing.json"
RATE_REVIEW_MAX_AGE_DAYS = 90
ZERO = Decimal("0")
LEDGER_COLUMNS = {
    "sequence", "event_id", "project_id", "response_id", "action_id", "action_type",
    "agent", "provider", "model", "timestamp_utc", "usage_status", "input_tokens",
    "cached_input_tokens", "output_tokens", "known_cost_usd", "provider_reported_cost_usd",
    "rate_card_cost_usd", "cost_method", "rate_snapshot", "event_payload", "previous_hash",
    "event_hash",
}


def dec(value: Any, field: str) -> Decimal:
    if not isinstance(value, str):
        raise ValueError(f"{field} must be supplied as a decimal string for exact arithmetic")
    if not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", value):
        raise ValueError(f"{field} must use plain non-negative decimal notation")
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        raise ValueError(f"{field} must be a decimal number")
    if not result.is_finite() or result < ZERO:
        raise ValueError(f"{field} must be a finite, non-negative number")
    return result


def iso_time(value: str) -> dt.datetime:
    parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("timestamp_utc must include a timezone")
    return parsed.astimezone(dt.timezone.utc)


def event_id_for_action(project_id: str, response_id: str, action_type: str, action_id: str) -> str:
    """Derive an idempotent event ID from host identifiers, without content."""
    identity = json.dumps([project_id, response_id, action_type, action_id], ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()


def month_bounds(month: str) -> tuple[str, str]:
    year, month_number = (int(part) for part in month.split("-", 1))
    first = dt.date(year, month_number, 1)
    next_first = dt.date(year + (month_number == 12), 1 if month_number == 12 else month_number + 1, 1)
    return (first.isoformat() + "T00:00:00Z", next_first.isoformat() + "T00:00:00Z")


def load_rates(path: Path) -> list[dict[str, Any]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("pricing registry must be a JSON object")
    rates = data.get("rates", [])
    if not isinstance(rates, list):
        raise ValueError("pricing registry 'rates' must be a list")
    seen_ids = set()
    required = ("rate_id", "provider", "model", "rate_key", "currency", "effective_from", "input_usd_per_million", "cached_input_usd_per_million", "output_usd_per_million", "source_url", "verified_on")
    for rate in rates:
        if not isinstance(rate, dict):
            raise ValueError("each pricing record must be a JSON object")
        missing = [field for field in required if not rate.get(field)]
        if missing:
            raise ValueError("pricing record is missing: " + ", ".join(missing))
        if rate["currency"] != "USD":
            raise ValueError("only verified USD rates can be used for USD cost reporting")
        if rate["rate_id"] in seen_ids:
            raise ValueError(f"duplicate rate_id: {rate['rate_id']}")
        seen_ids.add(rate["rate_id"])
        for field in ("input_usd_per_million", "cached_input_usd_per_million", "output_usd_per_million"):
            if not isinstance(rate[field], str):
                raise ValueError(f"{field} must be a decimal string")
            dec(rate[field], field)
        effective_from = dt.date.fromisoformat(rate["effective_from"])
        dt.date.fromisoformat(rate["verified_on"])
        if rate.get("effective_to"):
            if dt.date.fromisoformat(rate["effective_to"]) < effective_from:
                raise ValueError("pricing effective_to cannot precede effective_from")
        source = urlparse(rate["source_url"])
        if source.scheme != "https" or not source.netloc:
            raise ValueError("pricing source_url must be an HTTPS source")
    return rates


def find_rate(event: dict[str, Any], rates: list[dict[str, Any]], at: dt.datetime) -> dict[str, Any] | None:
    matches = []
    for rate in rates:
        if rate.get("provider") != event.get("provider") or rate.get("model") != event.get("model") or rate.get("rate_key") != event.get("rate_key"):
            continue
        start = dt.date.fromisoformat(rate["effective_from"])
        end = dt.date.fromisoformat(rate["effective_to"]) if rate.get("effective_to") else None
        if start <= at.date() and (end is None or at.date() <= end):
            matches.append(rate)
    if len(matches) > 1:
        raise ValueError("overlapping price records for this exact provider/model/date")
    return matches[0] if matches else None


def cost_for(event: dict[str, Any], rates: list[dict[str, Any]], at: dt.datetime) -> tuple[Decimal | None, str, dict[str, Any] | None, Decimal | None]:
    reported = dec(event["provider_reported_cost_usd"], "provider_reported_cost_usd") if event.get("provider_reported_cost_usd") is not None else None
    token_fields = ("input_tokens", "cached_input_tokens", "output_tokens")
    if any(event.get(field) is None for field in token_fields):
        return (reported, "provider_reported_usd" if reported is not None else "unknown_usage_or_cost", None, None)
    if event.get("usage_status") != "complete":
        return (reported, "provider_reported_usd" if reported is not None else "unknown_usage_or_cost", None, None)
    try:
        rate = find_rate(event, rates, at)
    except ValueError:
        return (reported, "provider_reported_usd" if reported is not None else "ambiguous_rate", None, None)
    if rate is None:
        return (reported, "provider_reported_usd" if reported is not None else "missing_rate", None, None)
    if rate.get("currency") != "USD":
        return (reported, "provider_reported_usd" if reported is not None else "unsupported_rate_currency", rate, None)
    rate_verified = dt.date.fromisoformat(rate["verified_on"])
    rate_age = (dt.datetime.now(dt.timezone.utc).date() - rate_verified).days
    if rate_age < 0 or rate_age > RATE_REVIEW_MAX_AGE_DAYS:
        return (reported, "provider_reported_usd" if reported is not None else "stale_rate", rate, None)

    input_tokens = int(event["input_tokens"])
    cached_tokens = int(event["cached_input_tokens"])
    output_tokens = int(event["output_tokens"])
    if min(input_tokens, cached_tokens, output_tokens) < 0 or cached_tokens > input_tokens:
        raise ValueError("token counts must be non-negative and cached_input_tokens cannot exceed input_tokens")
    input_rate = dec(rate["input_usd_per_million"], "input_usd_per_million")
    cached_rate = dec(rate["cached_input_usd_per_million"], "cached_input_usd_per_million")
    output_rate = dec(rate["output_usd_per_million"], "output_usd_per_million")
    uncached_tokens = input_tokens - cached_tokens
    amount = (Decimal(uncached_tokens) * input_rate + Decimal(cached_tokens) * cached_rate + Decimal(output_tokens) * output_rate) / Decimal(1_000_000)
    return (reported if reported is not None else amount,
            "provider_reported_usd" if reported is not None else "published_rate_calculation",
            rate, amount)


def connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=30)
    db.execute("PRAGMA foreign_keys=ON")
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if version == 2:
        # Hook adapters open a fresh process/connection for each event. Skip
        # repeated DDL on the normal path; retain structural checks and fail
        # closed if a versioned ledger is incomplete or missing expected guards.
        actual_columns = {row[1] for row in db.execute("PRAGMA table_info(usage_events)").fetchall()}
        if not LEDGER_COLUMNS.issubset(actual_columns):
            db.close()
            raise sqlite3.DatabaseError("usage ledger schema is unsupported; preserve the database and migrate it with the matching package version")
        required_triggers = {"usage_events_no_update", "usage_events_no_delete"}
        actual_triggers = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='trigger'").fetchall()}
        if not required_triggers.issubset(actual_triggers):
            db.close()
            raise sqlite3.DatabaseError("usage ledger immutability triggers are missing")
        journal_mode = db.execute("PRAGMA journal_mode").fetchone()[0]
        if str(journal_mode).lower() != "wal":
            db.execute("PRAGMA journal_mode=WAL")
        return db
    db.execute("PRAGMA journal_mode=WAL")
    db.executescript("""
        CREATE TABLE IF NOT EXISTS usage_events (
            sequence INTEGER PRIMARY KEY AUTOINCREMENT,
            event_id TEXT NOT NULL UNIQUE,
            project_id TEXT NOT NULL,
            response_id TEXT NOT NULL,
            action_id TEXT NOT NULL,
            action_type TEXT NOT NULL,
            agent TEXT NOT NULL,
            provider TEXT NOT NULL,
            model TEXT NOT NULL,
            timestamp_utc TEXT NOT NULL,
            usage_status TEXT NOT NULL,
            input_tokens INTEGER,
            cached_input_tokens INTEGER,
            output_tokens INTEGER,
            known_cost_usd TEXT,
            provider_reported_cost_usd TEXT,
            rate_card_cost_usd TEXT,
            cost_method TEXT NOT NULL,
            rate_snapshot TEXT,
            event_payload TEXT NOT NULL,
            previous_hash TEXT,
            event_hash TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS usage_response_idx ON usage_events(project_id, response_id);
        CREATE INDEX IF NOT EXISTS usage_month_idx ON usage_events(project_id, timestamp_utc);
        CREATE TRIGGER IF NOT EXISTS usage_events_no_update
        BEFORE UPDATE ON usage_events BEGIN SELECT RAISE(ABORT, 'usage events are immutable'); END;
        CREATE TRIGGER IF NOT EXISTS usage_events_no_delete
        BEFORE DELETE ON usage_events BEGIN SELECT RAISE(ABORT, 'usage events are immutable'); END;
    """)
    actual_columns = {row[1] for row in db.execute("PRAGMA table_info(usage_events)").fetchall()}
    if not LEDGER_COLUMNS.issubset(actual_columns):
        db.close()
        raise sqlite3.DatabaseError("usage ledger schema is unsupported; preserve the database and migrate it with the matching package version")
    if version == 0:
        # Preserve unversioned event history, then migrate derived aggregates below.
        db.execute("PRAGMA user_version=1")
        db.commit()
        version = 1
    if version == 1:
        # Monthly totals were derived data used by the retired fixed-threshold alert.
        db.execute("DROP TABLE IF EXISTS project_month_totals")
        db.execute("PRAGMA user_version=2")
        db.commit()
        version = 2
    if version != 2:
        db.close()
        raise sqlite3.DatabaseError(f"unsupported usage ledger schema version: {version}")
    return db


def validate_event(event: dict[str, Any]) -> tuple[str, dt.datetime]:
    if not isinstance(event, dict):
        raise ValueError("usage event must be a JSON object")
    allowed = {"event_id", "project_id", "response_id", "action_id", "action_type", "agent", "provider", "model", "rate_key", "timestamp_utc", "usage_status", "input_tokens", "cached_input_tokens", "output_tokens", "provider_reported_cost_usd"}
    extra = sorted(set(event) - allowed)
    if extra:
        raise ValueError("unsupported event fields (content is never stored): " + ", ".join(extra))
    if event.get("provider_reported_cost_usd") is not None and not isinstance(event["provider_reported_cost_usd"], str):
        raise ValueError("provider_reported_cost_usd must be a decimal string")
    required = ("event_id", "project_id", "response_id", "action_id", "action_type", "agent", "provider", "model", "rate_key", "timestamp_utc", "usage_status")
    missing = [field for field in required if not event.get(field)]
    if missing:
        raise ValueError("missing required event fields: " + ", ".join(missing))
    if event["action_type"] not in ("model", "tool"):
        raise ValueError("action_type must be 'model' or 'tool'")
    if event["usage_status"] not in ("complete", "partial", "unavailable", "not_applicable"):
        raise ValueError("usage_status must be complete, partial, unavailable, or not_applicable")
    if event["action_type"] == "tool" and event["usage_status"] != "not_applicable":
        raise ValueError("tool actions must use usage_status='not_applicable'; report tool charges with provider_reported_cost_usd")
    if event["action_type"] == "model" and event["usage_status"] == "not_applicable":
        raise ValueError("model actions cannot use usage_status='not_applicable'")
    if event["action_type"] == "tool" and any(event.get(field) is not None for field in ("input_tokens", "cached_input_tokens", "output_tokens")):
        raise ValueError("tool actions must not include model token fields")
    timestamp = iso_time(event["timestamp_utc"])
    if event["action_type"] == "model":
        for field in ("input_tokens", "cached_input_tokens", "output_tokens"):
            if event.get(field) is not None:
                number = event[field]
                if not isinstance(number, int) or isinstance(number, bool):
                    raise ValueError(f"{field} must be an integer")
                if number < 0:
                    raise ValueError(f"{field} must be non-negative")
                event[field] = number
        if event["usage_status"] == "complete" and any(event.get(f) is None for f in ("input_tokens", "cached_input_tokens", "output_tokens")):
            raise ValueError("complete model usage requires input_tokens, cached_input_tokens, and output_tokens")
        if event.get("cached_input_tokens") is not None and event.get("input_tokens") is None:
            raise ValueError("cached_input_tokens requires input_tokens because cached tokens are a subset")
        if event.get("input_tokens") is not None and event.get("cached_input_tokens") is not None and event["cached_input_tokens"] > event["input_tokens"]:
            raise ValueError("cached_input_tokens cannot exceed input_tokens")
    return str(event["event_id"]), timestamp


def record_event(event: dict[str, Any], db_path: Path = DEFAULT_DB, rates_path: Path = DEFAULT_RATES) -> dict[str, Any]:
    event_id, timestamp = validate_event(event)
    # Tool events and unavailable model usage cannot use token rate cards.
    # Avoid parsing the pricing registry for those common hook invocations.
    has_token_usage = all(event.get(field) is not None for field in ("input_tokens", "cached_input_tokens", "output_tokens"))
    rates = load_rates(rates_path) if event["action_type"] == "model" and event["usage_status"] == "complete" and has_token_usage else []
    known_cost, method, rate, calculated_cost = cost_for(event, rates, timestamp)
    provider_cost = dec(event["provider_reported_cost_usd"], "provider_reported_cost_usd") if event.get("provider_reported_cost_usd") is not None else None
    db = connect(db_path)
    try:
        db.execute("BEGIN IMMEDIATE")
        existing = db.execute("SELECT event_payload FROM usage_events WHERE event_id=?", (event_id,)).fetchone()
        if existing:
            stored_event = json.loads(existing[0])
            incoming_event = dict(event)
            # Retries can have a new observation timestamp for the same action.
            # Keep the first timestamp; compare all other event fields.
            stored_event.pop("timestamp_utc", None)
            incoming_event.pop("timestamp_utc", None)
            if stored_event != incoming_event:
                db.rollback()
                raise ValueError(f"event_id {event_id} already exists with different event data")
            db.rollback()
            return {"status": "duplicate_ignored", "event_id": event_id}

        rate_snapshot = json.dumps(rate, sort_keys=True) if rate else None
        previous_row = db.execute("SELECT event_hash FROM usage_events ORDER BY sequence DESC LIMIT 1").fetchone()
        previous_hash = previous_row[0] if previous_row else "0" * 64
        canonical = {
            "event": event, "timestamp_utc": timestamp.isoformat().replace("+00:00", "Z"),
            "known_cost_usd": str(known_cost) if known_cost is not None else None,
            "provider_reported_cost_usd": str(provider_cost) if provider_cost is not None else None,
            "rate_card_cost_usd": str(calculated_cost) if calculated_cost is not None else None,
            "cost_method": method, "rate_snapshot": json.loads(rate_snapshot) if rate_snapshot else None,
            "previous_hash": previous_hash,
        }
        event_hash = hashlib.sha256((previous_hash + json.dumps(canonical, sort_keys=True, separators=(",", ":"))).encode("utf-8")).hexdigest()
        db.execute("""INSERT INTO usage_events
            (event_id,project_id,response_id,action_id,action_type,agent,provider,model,timestamp_utc,usage_status,
             input_tokens,cached_input_tokens,output_tokens,known_cost_usd,provider_reported_cost_usd,rate_card_cost_usd,
             cost_method,rate_snapshot,event_payload,previous_hash,event_hash)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", (
            event_id, event["project_id"], event["response_id"], event["action_id"], event["action_type"],
            event["agent"], event["provider"], event["model"], timestamp.isoformat().replace("+00:00", "Z"),
            event["usage_status"], event.get("input_tokens"), event.get("cached_input_tokens"), event.get("output_tokens"),
            str(known_cost) if known_cost is not None else None,
            str(provider_cost) if provider_cost is not None else None,
            str(calculated_cost) if calculated_cost is not None else None, method, rate_snapshot,
            json.dumps(event, sort_keys=True, separators=(",", ":")), previous_hash, event_hash,
        ))
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
    return {
        "status": "recorded", "event_id": event_id, "usage_status": event["usage_status"],
        "input_tokens": event.get("input_tokens"), "cached_input_tokens": event.get("cached_input_tokens"),
        "output_tokens": event.get("output_tokens"), "known_cost_usd": str(known_cost) if known_cost is not None else None,
        "cost_method": method, "rate_id": rate.get("rate_id") if rate else None,
        "provider_reported_cost_usd": str(provider_cost) if provider_cost is not None else None,
        "rate_card_cost_usd": str(calculated_cost) if calculated_cost is not None else None,
    }


def _summarize_rows(
    project_id: str,
    scope: dict[str, Any],
    rows: list[tuple[Any, ...]],
    db_path: Path,
    expected_actions: int | None = None,
    include_actions: bool = False,
    verify_integrity: bool = False,
) -> dict[str, Any]:
    events = []
    action_count = 0
    known_costs: list[Decimal] = []
    provider_reported_costs: list[Decimal] = []
    rate_card_estimates: list[Decimal] = []
    token_total = 0
    complete_token_total = 0
    metered_model_calls = 0
    unknown_cost_actions = 0
    incomplete_usage_calls = 0
    for row in rows:
        (event_id, action_id, action_type, agent, provider, model, timestamp, usage_status,
         input_tokens, cached_tokens, output_tokens, amount, provider_cost, rate_cost, method, snapshot, event_hash) = row
        if action_type == "model":
            if usage_status == "complete":
                metered_model_calls += 1
                complete_token_total += int(input_tokens or 0) + int(output_tokens or 0)
            else:
                incomplete_usage_calls += 1
            token_total += int(input_tokens or 0) + int(output_tokens or 0)
        if amount is None:
            unknown_cost_actions += 1
        else:
            known_costs.append(Decimal(amount))
        if provider_cost is not None:
            provider_reported_costs.append(Decimal(provider_cost))
        if rate_cost is not None:
            rate_card_estimates.append(Decimal(rate_cost))
        action_count += 1
        if include_actions:
            events.append({
                "event_id": event_id, "action_id": action_id, "action_type": action_type, "agent": agent,
                "provider": provider, "model": model, "timestamp_utc": timestamp, "usage_status": usage_status,
                "input_tokens": input_tokens, "cached_input_tokens": cached_tokens, "output_tokens": output_tokens,
                "total_tokens": (input_tokens or 0) + (output_tokens or 0) if action_type == "model" and input_tokens is not None and output_tokens is not None else None,
                "known_cost_usd": amount, "cost_method": method, "rate_snapshot": json.loads(snapshot) if snapshot else None,
                "provider_reported_cost_usd": provider_cost, "rate_card_cost_usd": rate_cost,
                "rate_estimate_variance_usd": str(Decimal(rate_cost) - Decimal(provider_cost)) if rate_cost is not None and provider_cost is not None else None,
                "event_hash": event_hash,
            })
    result = {
        "project_id": project_id, **scope, "action_count": action_count,
        "complete_model_calls": metered_model_calls, "incomplete_model_calls": incomplete_usage_calls,
        "reported_tokens": token_total, "complete_call_tokens": complete_token_total,
        "known_cost_usd": str(sum(known_costs, ZERO)),
        "provider_reported_cost_total_usd": str(sum(provider_reported_costs, ZERO)),
        "rate_card_estimate_total_usd": str(sum(rate_card_estimates, ZERO)),
        "unknown_cost_actions": unknown_cost_actions,
        "event_capture_coverage": ("complete" if expected_actions == action_count else "incomplete") if expected_actions is not None else "not_verifiable_without_adapter_action_count",
        "token_coverage": ("complete" if expected_actions == action_count and incomplete_usage_calls == 0 else "incomplete") if expected_actions is not None else "not_verifiable_without_adapter_action_count",
        "cost_coverage": "unknown" if not action_count else ("complete" if unknown_cost_actions == 0 else "incomplete"),
        "expected_action_count": expected_actions,
        "ledger_integrity": verify_ledger(db_path) if verify_integrity else {"status": "not_checked", "instruction": "run the verify command at startup and on the configured audit schedule"},
        "cost_notice": "Known USD amounts only; provider-reported amounts are preferred, otherwise published rate-card calculations are estimates. Unknown or unmetered actions are excluded. Local hash chaining is tamper-evident, not tamper-proof.",
    }
    if include_actions:
        result["events"] = events
    return result


def report_for_responses(
    project_id: str,
    response_ids: list[str] | tuple[str, ...],
    db_path: Path,
    include_actions: bool = False,
    verify_integrity: bool = False,
) -> dict[str, Any]:
    unique_ids = list(dict.fromkeys(str(item) for item in response_ids if isinstance(item, str) and item))
    rows: list[tuple[Any, ...]] = []
    if unique_ids:
        placeholders = ",".join("?" for _ in unique_ids)
        db = connect(db_path)
        try:
            rows = db.execute(
                f"""SELECT event_id,action_id,action_type,agent,provider,model,timestamp_utc,usage_status,
                    input_tokens,cached_input_tokens,output_tokens,known_cost_usd,provider_reported_cost_usd,rate_card_cost_usd,cost_method,rate_snapshot,event_hash
                    FROM usage_events WHERE project_id=? AND response_id IN ({placeholders}) ORDER BY timestamp_utc,event_id""",
                [project_id, *unique_ids],
            ).fetchall()
        finally:
            db.close()
    return _summarize_rows(
        project_id, {"response_ids": unique_ids}, rows, db_path,
        include_actions=include_actions, verify_integrity=verify_integrity,
    )


def report(project_id: str, response_id: str | None, db_path: Path, expected_actions: int | None = None, include_actions: bool = False, verify_integrity: bool = False) -> dict[str, Any]:
    db = connect(db_path)
    try:
        if response_id:
            rows = db.execute("""SELECT event_id,action_id,action_type,agent,provider,model,timestamp_utc,usage_status,
                input_tokens,cached_input_tokens,output_tokens,known_cost_usd,provider_reported_cost_usd,rate_card_cost_usd,cost_method,rate_snapshot,event_hash
                FROM usage_events WHERE project_id=? AND response_id=? ORDER BY timestamp_utc,event_id""",
                (project_id, response_id)).fetchall()
            scope = {"response_id": response_id}
        else:
            current_month = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m")
            month_start, month_end = month_bounds(current_month)
            rows = db.execute("""SELECT event_id,action_id,action_type,agent,provider,model,timestamp_utc,usage_status,
                input_tokens,cached_input_tokens,output_tokens,known_cost_usd,provider_reported_cost_usd,rate_card_cost_usd,cost_method,rate_snapshot,event_hash
                FROM usage_events WHERE project_id=? AND timestamp_utc>=? AND timestamp_utc<? ORDER BY timestamp_utc,event_id""",
                (project_id, month_start, month_end)).fetchall()
            scope = {"period_utc": current_month}
    finally:
        db.close()
    include_actions = include_actions or response_id is not None
    return _summarize_rows(
        project_id, scope, rows, db_path,
        expected_actions=expected_actions, include_actions=include_actions, verify_integrity=verify_integrity,
    )


def verify_ledger(db_path: Path) -> dict[str, Any]:
    db = connect(db_path)
    previous = "0" * 64
    checked = 0
    try:
        rows = db.execute("""SELECT event_payload,timestamp_utc,known_cost_usd,provider_reported_cost_usd,rate_card_cost_usd,cost_method,rate_snapshot,previous_hash,event_hash,project_id,response_id,event_id
            FROM usage_events ORDER BY sequence""").fetchall()
    finally:
        db.close()
    for index, row in enumerate(rows, start=1):
        event_payload, timestamp, amount, provider_cost, rate_cost, method, snapshot, prev_hash, event_hash, project_id, response_id, event_id = row
        if prev_hash != previous:
            return {"status": "integrity_error", "sequence": index, "problem": "previous hash does not match"}
        canonical = {
            "event": json.loads(event_payload), "timestamp_utc": timestamp,
            "known_cost_usd": amount, "provider_reported_cost_usd": provider_cost,
            "rate_card_cost_usd": rate_cost, "cost_method": method,
            "rate_snapshot": json.loads(snapshot) if snapshot else None,
            "previous_hash": prev_hash,
        }
        expected = hashlib.sha256((prev_hash + json.dumps(canonical, sort_keys=True, separators=(",", ":"))).encode("utf-8")).hexdigest()
        if expected != event_hash:
            return {"status": "integrity_error", "sequence": index, "problem": "event hash does not match"}
        previous = event_hash
        checked += 1
    return {"status": "verified", "events_checked": checked, "last_hash": previous}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--rates", type=Path, default=DEFAULT_RATES)
    subs = parser.add_subparsers(dest="command", required=True)
    ingest = subs.add_parser("record", help="record one model or tool action from a JSON event")
    ingest.add_argument("--event", type=Path, required=True, help="JSON file, or '-' to read one JSON event from stdin")
    summary = subs.add_parser("report", help="report response or current UTC month usage")
    summary.add_argument("--project-id", required=True)
    summary.add_argument("--response-id")
    summary.add_argument("--expected-actions", type=int, help="authoritative action count from the host adapter for this response")
    summary.add_argument("--include-actions", action="store_true", help="include per-action rows in a project-month report")
    summary.add_argument("--verify-ledger", action="store_true", help="perform a full ledger integrity scan (linear in ledger size)")
    subs.add_parser("verify", help="check the local event hash chain")
    args = parser.parse_args()
    try:
        if args.command == "record":
            raw = sys.stdin.read() if str(args.event) == "-" else args.event.read_text(encoding="utf-8")
            result = record_event(json.loads(raw), args.db, args.rates)
        else:
            if args.command == "report":
                result = report(args.project_id, args.response_id, args.db, args.expected_actions, args.include_actions, args.verify_ledger)
            else:
                result = verify_ledger(args.db)
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0
    except (OSError, json.JSONDecodeError, ValueError, KeyError, sqlite3.Error) as exc:
        print(json.dumps({"status": "error", "message": str(exc)}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
