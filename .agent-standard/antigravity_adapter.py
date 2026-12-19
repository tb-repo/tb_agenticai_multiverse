#!/usr/bin/env python3
"""Google Antigravity hook adapter for the local usage meter.

Current documented PostInvocation hooks do not include token counts or billed
cost, so model calls are recorded as unavailable rather than estimated.
"""

from __future__ import annotations

import datetime as dt
import json
import sys
import uuid
from pathlib import Path
from typing import Any

import usage_meter


def to_event(payload: dict[str, Any], config: dict[str, Any]) -> dict[str, Any] | None:
    event_name = payload.get("hookEventName")
    if event_name not in {"PostInvocation", "PostToolUse"}:
        return None
    project_id = config.get("project_id")
    provider_id = config.get("provider_id")
    if not isinstance(project_id, str) or not project_id.strip():
        raise ValueError("adapter config requires a non-empty project_id")
    if not isinstance(provider_id, str) or not provider_id.strip() or provider_id.startswith("configure-"):
        raise ValueError("adapter config requires the exact provider_id for the selected model")
    conversation_id = payload.get("conversationId")
    if not conversation_id:
        raise ValueError("Antigravity hook payload did not include conversationId")
    response_id = str(conversation_id)
    base = {
        "project_id": project_id,
        "response_id": response_id,
        "timestamp_utc": dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z"),
        "agent": config.get("agent_name", "Antigravity"),
    }
    if event_name == "PostInvocation":
        raw_action_id = payload.get("invocationNum")
        action_id = str(raw_action_id) if isinstance(raw_action_id, (str, int)) and not isinstance(raw_action_id, bool) and str(raw_action_id) else uuid.uuid4().hex
        return {**base,
            "event_id": usage_meter.event_id_for_action(project_id, response_id, "model", action_id),
            "action_id": action_id,
            "action_type": "model", "provider": provider_id,
            "model": str(payload.get("modelName") or "unknown"),
            "rate_key": config.get("rate_key", "standard"),
            "usage_status": "unavailable",
            "input_tokens": None, "cached_input_tokens": None, "output_tokens": None}
    tool_call = payload.get("toolCall") if isinstance(payload.get("toolCall"), dict) else {}
    raw_action_id = tool_call.get("id")
    action_id = str(raw_action_id) if isinstance(raw_action_id, (str, int)) and not isinstance(raw_action_id, bool) and str(raw_action_id) else uuid.uuid4().hex
    return {**base,
        "event_id": usage_meter.event_id_for_action(project_id, response_id, "tool", action_id),
        "action_id": action_id,
        "action_type": "tool", "provider": "antigravity-tool-runtime",
        "model": str(tool_call.get("name") or "unknown-tool"),
        "rate_key": "not_applicable", "usage_status": "not_applicable"}


def main() -> int:
    try:
        payload = json.load(sys.stdin)
        if not isinstance(payload, dict):
            raise ValueError("Antigravity hook input must be a JSON object")
        workspace = Path.cwd().resolve(strict=True)
        reported_cwd = payload.get("cwd")
        if reported_cwd is not None and (not isinstance(reported_cwd, str) or Path(reported_cwd).resolve(strict=True) != workspace):
            raise ValueError("hook cwd does not match the process working directory")
        config_path = workspace / ".agent-standard" / "antigravity-adapter.json"
        config_path = config_path.resolve(strict=True)
        if not config_path.is_relative_to(workspace):
            raise ValueError("adapter config resolves outside the workspace")
        config = json.loads(config_path.read_text(encoding="utf-8"))
        if not isinstance(config, dict):
            raise ValueError("Antigravity adapter config must be a JSON object")
        event = to_event(payload, config)
        if event is not None:
            db_path = (workspace / ".agent-standard" / "usage-ledger.sqlite3").resolve(strict=False)
            if not db_path.is_relative_to(workspace):
                raise ValueError("usage ledger resolves outside the workspace")
            usage_meter.record_event(event, db_path)
        return 0
    except (OSError, json.JSONDecodeError, ValueError, KeyError, TypeError, RuntimeError) as exc:
        print(f"Antigravity usage adapter error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
