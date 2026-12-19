#!/usr/bin/env python3
"""Run offline structural and review-age checks for the portable standard."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
from pathlib import Path
from urllib.parse import unquote, urlparse


ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
from contract_validation import validate_agent_result, validate_project_profile, validate_task_capsule
try:
    from jsonschema import Draft202012Validator
except ImportError:  # Keep the core package usable without third-party dependencies.
    Draft202012Validator = None


REQUIRED_MARKERS = {
    "README.md": ("## Adopt in another repository", "## Current integration state"),
    "AGENT_STANDARD.md": ("## Working contract", "## Security and privacy baseline", "## AI system controls", "## Token, cost, and latency discipline"),
    "MODEL_SELECTION.md": ("## Selection order", "## Logical profiles", "## Host adapter contract"),
    "AGENT_ROSTER.md": ("## Roles", "## Workflow and invocation rules", "## Acceptance and confidence"),
    "AGENT_RUNTIME_CONTRACT.md": ("## Non-negotiable rules", "meter every model/tool action"),
    "RUNTIME_ARCHITECTURE.md": ("## Trust boundaries", "project profile", "## Host integration still required"),
    "PROVIDER_ADAPTERS.md": ("## Required host controls", "## Portability limits"),
    "ADAPTER_CONFORMANCE.md": ("## OpenAI API", "## Codex", "## Google Antigravity", "Live conformance"),
    "STANDARDS.md": ("Agent Control Standard", "OWASP AI Testing Guide"),
    "USAGE_METERING.md": ("## On-demand spend reporting and configurable budgets", "unknown", "pricing.json"),
    "AGENT_FLOW.md": ("```mermaid", "Saraswati", "Host-dependent work and limits"),
    "FILE_GUIDE.md": ("## Runtime, validation, and policy", "## Usage and cost analysis"),
    "CHANGELOG.md": (),
}
JSON_FILES = (
    "task-capsule.schema.json", "task-capsule.example.json", "agent-result.schema.json", "usage-event.schema.json", "pricing.schema.json",
    "project-profile.schema.json", "pricing.json", "project-profile.example.json", "budgets.schema.json", "budgets.example.json",
    "codex-adapter.example.json", "antigravity-adapter.example.json",
)
REQUIRED_FILES = tuple(REQUIRED_MARKERS) + JSON_FILES + ("usage_meter.py", "contract_validation.py", "policy_gate.py", "agent_runtime.py", "budget_check.py", "spend_report.py", "codex_adapter.py", "antigravity_adapter.py", "openai_backend.py", "tests/test_agent_runtime.py", "tests/test_budget_check.py", "tests/test_codex_adapter.py", "tests/test_antigravity_adapter.py", "tests/test_openai_backend.py", "tests/test_contract_validation.py", "tests/test_policy_gate.py", "tests/test_usage_meter.py")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--max-age-days", type=int, default=90)
    parser.add_argument("--today", help="Override date (YYYY-MM-DD) for a repeatable check")
    args = parser.parse_args()
    today = dt.date.fromisoformat(args.today) if args.today else dt.datetime.now(dt.timezone.utc).date()
    errors: list[str] = []

    for filename in REQUIRED_FILES:
        if not (ROOT / filename).is_file():
            errors.append(f"Missing required file: {filename}")

    for filename, markers in REQUIRED_MARKERS.items():
        path = ROOT / filename
        if not path.is_file():
            errors.append(f"Missing required file: {filename}")
            continue
        content = path.read_text(encoding="utf-8")
        for marker in markers:
            if marker not in content:
                errors.append(f"{filename}: missing marker: {marker}")
        for target in re.findall(r"\]\(([^)]+)\)", content):
            parsed = urlparse(target)
            if parsed.scheme or target.startswith("#"):
                continue
            local_target = unquote(parsed.path)
            if not local_target:
                continue
            resolved = (path.parent / local_target).resolve()
            if not resolved.is_file():
                errors.append(f"{filename}: broken local link: {target}")

    parsed_json: dict[str, object] = {}
    for filename in JSON_FILES:
        path = ROOT / filename
        try:
            parsed_json[filename] = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            errors.append(f"Missing required file: {filename}")
        except json.JSONDecodeError as exc:
            errors.append(f"{filename}: invalid JSON at line {exc.lineno}: {exc.msg}")

    policy_path = ROOT / "AGENT_STANDARD.md"
    if policy_path.is_file():
        content = policy_path.read_text(encoding="utf-8")
        version = re.search(r"\*\*Version:\*\*\s*(\d+\.\d+\.\d+)", content)
        reviewed_match = re.search(r"\*\*Reviewed:\*\*\s*(\d{4}-\d{2}-\d{2})", content)
        if not version:
            errors.append("AGENT_STANDARD.md: missing semantic Version")
        if not reviewed_match:
            errors.append("AGENT_STANDARD.md: missing Reviewed date (YYYY-MM-DD)")
        else:
            reviewed = dt.date.fromisoformat(reviewed_match.group(1))
            age = (today - reviewed).days
            if age < 0:
                errors.append(f"Review date {reviewed} is in the future relative to {today}")
            elif age > args.max_age_days:
                errors.append(f"Review is {age} days old; review due after {args.max_age_days} days")
        changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8") if (ROOT / "CHANGELOG.md").exists() else ""
        release_headings = re.findall(r"^##\s+(\d+\.\d+\.\d+)(?:\s|$)", changelog, re.MULTILINE)
        if version and (not release_headings or release_headings[0] != version.group(1)):
            errors.append("CHANGELOG.md: latest release heading does not match AGENT_STANDARD.md version")

    pricing = parsed_json.get("pricing.json")
    if isinstance(pricing, dict):
        rates = pricing.get("rates")
        if not isinstance(rates, list):
            errors.append("pricing.json: rates must be an array")
        else:
            required_rate = ("rate_id", "provider", "model", "rate_key", "currency", "effective_from", "input_usd_per_million", "cached_input_usd_per_million", "output_usd_per_million", "source_url", "verified_on")
            rate_ids: set[str] = set()
            for index, rate in enumerate(rates):
                if not isinstance(rate, dict):
                    errors.append(f"pricing.json: rates[{index}] must be an object")
                    continue
                missing = [key for key in required_rate if key not in rate]
                if missing:
                    errors.append(f"pricing.json: rates[{index}] missing {', '.join(missing)}")
                rate_id = rate.get("rate_id")
                if isinstance(rate_id, str) and rate_id in rate_ids:
                    errors.append(f"pricing.json: duplicate rate_id {rate_id}")
                if isinstance(rate_id, str):
                    rate_ids.add(rate_id)

    profile_example = parsed_json.get("project-profile.example.json")
    if profile_example is not None:
        for error in validate_project_profile(profile_example):
            errors.append(f"project-profile.example.json: {error}")
    task_example = parsed_json.get("task-capsule.example.json")
    if task_example is not None:
        for error in validate_task_capsule(task_example):
            errors.append(f"task-capsule.example.json: {error}")
    result_example = None
    if (isinstance(task_example, dict)
            and isinstance(task_example.get("acceptance_criteria"), list)
            and isinstance(task_example.get("task_id"), str)
            and isinstance(task_example.get("assignment_role"), str)):
        result_example = {
            "task_id": task_example["task_id"], "agent": task_example["assignment_role"],
            "status": "BLOCKED", "findings": [], "evidence": [],
            "criteria": [{"criterion_id": criterion["criterion_id"],
                          "status": "not_checked", "evidence_ids": []}
                         for criterion in task_example["acceptance_criteria"]],
            "assumptions": [], "uncertainty": [], "risks": [],
        }
        for error in validate_agent_result(result_example, task_example):
            errors.append(f"synthetic agent-result example: {error}")

    if Draft202012Validator is not None:
        schema_pairs = (
            ("project-profile.schema.json", "project-profile.example.json", parsed_json.get("project-profile.example.json")),
            ("task-capsule.schema.json", "task-capsule.example.json", task_example),
            ("agent-result.schema.json", "synthetic agent-result", result_example),
            ("pricing.schema.json", "pricing.json", parsed_json.get("pricing.json")),
            ("budgets.schema.json", "budgets.example.json", parsed_json.get("budgets.example.json")),
        )
        for schema_name in (name for name in JSON_FILES if name.endswith(".schema.json")):
            schema = parsed_json.get(schema_name)
            if isinstance(schema, dict):
                try:
                    Draft202012Validator.check_schema(schema)
                except Exception as exc:
                    errors.append(f"{schema_name}: invalid JSON Schema: {exc}")
        for schema_name, example_name, example in schema_pairs:
            schema = parsed_json.get(schema_name)
            if isinstance(schema, dict) and example is not None:
                for error in Draft202012Validator(schema).iter_errors(example):
                    errors.append(f"{example_name}: does not satisfy {schema_name}: {error.message}")

    if errors:
        for error in errors:
            print(f"ERROR: {error}", file=sys.stderr)
        return 1
    schema_status = "JSON Schema examples checked" if Draft202012Validator is not None else "JSON Schema validation skipped (optional jsonschema package is not installed)"
    print(f"Offline structure, JSON, contract examples, version, and review-date checks passed; {schema_status}. External source freshness and host-adapter enforcement require separate review.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
