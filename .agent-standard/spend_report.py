#!/usr/bin/env python3
"""Report recorded spend and token usage without making any AI calls."""

from __future__ import annotations

import argparse
import datetime as dt
import json
from decimal import Decimal
from pathlib import Path

from usage_meter import DEFAULT_DB, connect


def utc_bound(value: str | None, name: str) -> str | None:
    if value is None:
        return None
    parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError(f"{name} must include a timezone, for example 2026-12-12T00:00:00Z")
    return parsed.astimezone(dt.timezone.utc).isoformat().replace("+00:00", "Z")


def make_report(project_id: str, db_path: Path, response_id: str | None = None,
                start_utc: str | None = None, end_utc: str | None = None,
                include_actions: bool = False) -> dict:
    if response_id and (start_utc or end_utc):
        raise ValueError("choose response_id or a time range, not both")
    start = utc_bound(start_utc, "from_utc")
    end = utc_bound(end_utc, "to_utc")
    if start and end and start >= end:
        raise ValueError("from_utc must be earlier than to_utc")
    clauses = ["project_id=?"]
    params: list[str] = [project_id]
    scope: dict[str, str] = {"scope": "all_time"}
    if response_id:
        clauses.append("response_id=?")
        params.append(response_id)
        scope = {"scope": "response", "response_id": response_id}
        include_actions = True
    else:
        if start:
            clauses.append("timestamp_utc>=?")
            params.append(start)
        if end:
            clauses.append("timestamp_utc<?")
            params.append(end)
        if start or end:
            scope = {"scope": "time_range", **({"from_utc": start} if start else {}), **({"to_utc_exclusive": end} if end else {})}
    query = "SELECT event_id,action_id,action_type,agent,provider,model,timestamp_utc,usage_status,input_tokens,cached_input_tokens,output_tokens,known_cost_usd,provider_reported_cost_usd,rate_card_cost_usd,cost_method FROM usage_events WHERE " + " AND ".join(clauses) + " ORDER BY timestamp_utc,event_id"
    db = connect(db_path)
    try:
        rows = db.execute(query, params).fetchall()
    finally:
        db.close()
    known = Decimal(0)
    provider_cost = Decimal(0)
    estimate_cost = Decimal(0)
    input_tokens = output_tokens = complete_calls = incomplete_calls = unknown_cost_actions = 0
    actions = []
    for row in rows:
        event_id, action_id, action_type, agent, provider, model, timestamp, status, input_count, cached_count, output_count, amount, reported, estimate, method = row
        if action_type == "model":
            input_tokens += input_count or 0
            output_tokens += output_count or 0
            if status == "complete":
                complete_calls += 1
            else:
                incomplete_calls += 1
        if amount is None:
            unknown_cost_actions += 1
        else:
            known += Decimal(amount)
        if reported is not None:
            provider_cost += Decimal(reported)
        if estimate is not None:
            estimate_cost += Decimal(estimate)
        if include_actions:
            actions.append({"event_id": event_id, "action_id": action_id, "action_type": action_type,
                "agent": agent, "provider": provider, "model": model, "timestamp_utc": timestamp,
                "usage_status": status, "input_tokens": input_count, "cached_input_tokens": cached_count,
                "output_tokens": output_count, "known_cost_usd": amount, "cost_method": method,
                "provider_reported_cost_usd": reported, "rate_card_estimate_usd": estimate})
    result = {"project_id": project_id, **scope, "action_count": len(rows),
        "complete_model_calls": complete_calls, "incomplete_model_calls": incomplete_calls,
        "input_tokens": input_tokens, "output_tokens": output_tokens,
        "known_cost_usd": str(known), "provider_reported_cost_usd": str(provider_cost),
        "rate_card_estimate_usd": str(estimate_cost), "unknown_cost_actions": unknown_cost_actions,
        "cost_coverage": "unknown" if not rows else ("complete" if unknown_cost_actions == 0 else "incomplete"),
        "note": "Known USD costs only; rate-card amounts are estimates. Unknown costs are not treated as zero."}
    if include_actions:
        result["actions"] = actions
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-id", required=True)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--response-id")
    parser.add_argument("--from-utc", help="inclusive ISO-8601 time bound")
    parser.add_argument("--to-utc", help="exclusive ISO-8601 time bound")
    parser.add_argument("--include-actions", action="store_true")
    args = parser.parse_args()
    try:
        print(json.dumps(make_report(args.project_id, args.db, args.response_id, args.from_utc, args.to_utc, args.include_actions), indent=2))
        return 0
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
