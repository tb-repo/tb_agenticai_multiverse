#!/usr/bin/env python3
"""Codex lifecycle-hook adapter for the local usage meter.

Only normalized IDs, provider/model metadata, token counts, and action type are
persisted. Hook payload prompts, tool arguments, and tool output are discarded.
"""

from __future__ import annotations

import datetime as dt
import json
import sys
import uuid
from pathlib import Path
from typing import Any

import usage_meter


def _count(value: Any) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return None


def _host_action_id(payload: dict[str, Any], *fields: str) -> str | None:
    for field in fields:
        value = payload.get(field)
        if isinstance(value, (str, int)) and not isinstance(value, bool) and str(value).strip():
            return str(value)
    return None


def to_event(payload: dict[str, Any], config: dict[str, Any]) -> dict[str, Any] | None:
    event_name = payload.get("hook_event_name")
    if event_name not in {"PostModelRequest", "PostToolUse"}:
        return None
    project_id = config.get("project_id")
    if not isinstance(project_id, str) or not project_id.strip():
        raise ValueError("adapter config requires a non-empty project_id")
    response_id = payload.get("turn_id") or payload.get("session_id")
    if not response_id:
        raise ValueError("Codex hook payload did not include turn_id or session_id")
    now = dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z")
    if event_name == "PostModelRequest":
        provider_id = config.get("provider_id")
        if not isinstance(provider_id, str) or not provider_id.strip() or provider_id.startswith("configure-"):
            raise ValueError("Codex adapter config requires the exact provider_id for the selected model")
        usage = payload.get("token_usage")
        usage = usage if isinstance(usage, dict) else {}
        input_tokens = _count(usage.get("input_tokens"))
        cached_tokens = _count(usage.get("cached_input_tokens"))
        output_tokens = _count(usage.get("output_tokens"))
        complete = all(value is not None for value in (input_tokens, cached_tokens, output_tokens))
        model = payload.get("model") if isinstance(payload.get("model"), str) else "unknown"
        action_id = _host_action_id(payload, "model_request_id", "request_id", "call_id", "event_id") or uuid.uuid4().hex
        response_id = str(response_id)
        event = {
            "event_id": usage_meter.event_id_for_action(project_id, response_id, "model", action_id),
            "project_id": project_id,
            "response_id": response_id,
            "action_id": action_id,
            "action_type": "model",
            "agent": payload.get("agent_type") or config.get("agent_name", "Codex"),
            "provider": provider_id,
            "model": model,
            "rate_key": config.get("rate_key", "standard"),
            "timestamp_utc": now,
            "usage_status": "complete" if complete else "unavailable",
            "input_tokens": input_tokens if complete else None,
            "cached_input_tokens": cached_tokens if complete else None,
            "output_tokens": output_tokens if complete else None,
        }
    else:
        action_id = _host_action_id(payload, "tool_use_id", "tool_call_id") or uuid.uuid4().hex
        response_id = str(response_id)
        event = {
            "event_id": usage_meter.event_id_for_action(project_id, response_id, "tool", action_id),
            "project_id": project_id,
            "response_id": response_id,
            "action_id": action_id,
            "action_type": "tool",
            "agent": payload.get("agent_type") or config.get("agent_name", "Codex"),
            "provider": "codex-tool-runtime",
            "model": str(payload.get("tool_name") or "unknown-tool"),
            "rate_key": "not_applicable",
            "timestamp_utc": now,
            "usage_status": "not_applicable",
        }
    return event


def main() -> int:
    try:
        payload = json.load(sys.stdin)
        if not isinstance(payload, dict):
            raise ValueError("Codex hook input must be a JSON object")
        workspace = Path.cwd().resolve(strict=True)
        reported_cwd = payload.get("cwd")
        if reported_cwd is not None and (not isinstance(reported_cwd, str) or Path(reported_cwd).resolve(strict=True) != workspace):
            raise ValueError("hook cwd does not match the process working directory")
        config_path = workspace / ".agent-standard" / "codex-adapter.json"
        config_path = config_path.resolve(strict=True)
        if not config_path.is_relative_to(workspace):
            raise ValueError("adapter config resolves outside the workspace")
        config = json.loads(config_path.read_text(encoding="utf-8"))
        if not isinstance(config, dict):
            raise ValueError("Codex adapter config must be a JSON object")
        event = to_event(payload, config)
        if event is not None:
            db_path = (workspace / ".agent-standard" / "usage-ledger.sqlite3").resolve(strict=False)
            if not db_path.is_relative_to(workspace):
                raise ValueError("usage ledger resolves outside the workspace")
            usage_meter.record_event(event, db_path)
        return 0
    except (OSError, json.JSONDecodeError, ValueError, KeyError, TypeError, RuntimeError) as exc:
        print(f"Codex usage adapter error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
