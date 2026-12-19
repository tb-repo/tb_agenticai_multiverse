"""Small dependency-free business-rule validation for agent contracts.

This module checks security-relevant task and result invariants. Hosts should
also validate complete JSON Schema documents where a schema validator exists.
"""

from __future__ import annotations

import datetime as dt
import re
from typing import Any


ROLES = {"Brahma", "Saraswati", "Vishvakarma", "Vishnu", "Shiva", "Parvati"}
RISK_TIERS = {"routine", "elevated", "critical"}
DATA_CLASSES = {"public", "internal", "confidential", "restricted"}
OPERATIONS = {
    "inspect", "search", "propose_design", "write_assigned_paths", "run_checks",
    "delegate_role", "reconcile", "request_human_decision",
}
MODEL_PROFILES = {
    "role_default", "fast_low_cost", "coding", "reasoning", "security_review",
    "independent_verification",
}
TASK_FIELDS = {
    "task_id", "objective", "risk_tier", "data_classification", "assignment_role",
    "model_profile", "allowed_paths", "allowed_operations", "allowed_check_ids",
    "constraints", "repository_context", "acceptance_criteria", "dependencies",
    "execution_limits",
}
RESULT_STATUSES = {"COMPLETE", "BLOCKED", "NEEDS_INPUT", "NOT_APPLICABLE"}
CRITERION_STATUSES = {"pass", "fail", "not_checked"}
COUNCIL_AGREEMENT_STATUSES = {"propose", "agree", "disagree"}
EVIDENCE_VERIFICATIONS = {"direct", "deterministic_check", "primary_source", "human_review", "unverified"}
PROFILE_APPROVALS = {
    "scope_change", "material_architecture_decision", "security_risk_acceptance",
    "external_data_disclosure", "destructive_action", "production_release", "merge",
    "spend", "permission_change", "residual_critical_risk",
}
RFC3339_DATETIME = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})$")


def _string_list(value: Any, label: str, errors: list[str], *, unique: bool = False) -> bool:
    if not isinstance(value, list) or any(not isinstance(item, str) or not item for item in value):
        errors.append(f"{label} must be an array of non-empty strings")
        return False
    if unique and len(value) != len(set(value)):
        errors.append(f"{label} must not contain duplicates")
        return False
    return True


def _validate_evidence_refs(refs: Any, label: str, evidence_by_id: dict[str, dict[str, Any]], errors: list[str]) -> bool:
    if not isinstance(refs, list) or any(not isinstance(ref, str) or not ref.strip() for ref in refs):
        errors.append(f"{label} evidence_ids must be an array of non-empty strings")
        return False
    if len(refs) != len(set(refs)):
        errors.append(f"{label} evidence_ids must be unique")
        return False
    for ref in refs:
        if ref not in evidence_by_id:
            errors.append(f"{label} references unknown evidence {ref}")
        elif evidence_by_id[ref].get("verification") == "unverified":
            errors.append(f"{label} relies on unverified evidence {ref}")
    return True


def validate_task_capsule(task: Any) -> list[str]:
    """Return contract errors; an empty list means safe for gate evaluation."""
    if not isinstance(task, dict):
        return ["task capsule must be an object"]
    errors: list[str] = []
    required = {
        "task_id", "objective", "risk_tier", "data_classification", "assignment_role",
        "allowed_paths", "allowed_operations", "acceptance_criteria", "dependencies",
    }
    missing = sorted(required - task.keys())
    extra = sorted(task.keys() - TASK_FIELDS)
    if missing:
        errors.append("missing task fields: " + ", ".join(missing))
    if extra:
        errors.append("unsupported task fields: " + ", ".join(extra))
    for key in ("task_id", "objective"):
        if key in task and (not isinstance(task[key], str) or not task[key].strip()):
            errors.append(f"{key} must be a non-empty string")
    if "risk_tier" in task and (not isinstance(task["risk_tier"], str) or task["risk_tier"] not in RISK_TIERS):
        errors.append("risk_tier is invalid")
    if "data_classification" in task and (not isinstance(task["data_classification"], str) or task["data_classification"] not in DATA_CLASSES):
        errors.append("data_classification is invalid")
    if "assignment_role" in task and (not isinstance(task["assignment_role"], str) or task["assignment_role"] not in ROLES):
        errors.append("assignment_role is invalid")
    if "model_profile" in task and (not isinstance(task["model_profile"], str) or task["model_profile"] not in MODEL_PROFILES):
        errors.append("model_profile is invalid")

    paths_ok = _string_list(task.get("allowed_paths"), "allowed_paths", errors, unique=True)
    operations_ok = _string_list(task.get("allowed_operations"), "allowed_operations", errors, unique=True)
    checks_ok = True
    if "allowed_check_ids" in task:
        checks_ok = _string_list(task["allowed_check_ids"], "allowed_check_ids", errors, unique=True)
    elif operations_ok and "run_checks" in task.get("allowed_operations", []):
        errors.append("allowed_check_ids is required when run_checks is allowed")
        checks_ok = False
    if paths_ok and not task.get("allowed_paths"):
        errors.append("allowed_paths must contain at least one path")
    if operations_ok:
        invalid = sorted(set(task.get("allowed_operations", [])) - OPERATIONS)
        if invalid:
            errors.append("unsupported allowed_operations: " + ", ".join(invalid))
        if "run_checks" in task.get("allowed_operations", []) and checks_ok and not task.get("allowed_check_ids"):
            errors.append("allowed_check_ids must be non-empty when run_checks is allowed")
    if checks_ok and "allowed_check_ids" in task and operations_ok and "run_checks" not in task.get("allowed_operations", []) and task["allowed_check_ids"]:
        errors.append("allowed_check_ids must be empty unless run_checks is allowed")

    for key in ("constraints", "repository_context", "dependencies"):
        if key in task:
            _string_list(task[key], key, errors)
    criteria = task.get("acceptance_criteria")
    if not isinstance(criteria, list) or not criteria:
        errors.append("acceptance_criteria must be a non-empty array")
    else:
        ids: list[str] = []
        for index, criterion in enumerate(criteria):
            if not isinstance(criterion, dict) or set(criterion) != {"criterion_id", "description"}:
                errors.append(f"acceptance_criteria[{index}] must contain criterion_id and description only")
                continue
            if any(not isinstance(criterion[k], str) or not criterion[k].strip() for k in ("criterion_id", "description")):
                errors.append(f"acceptance_criteria[{index}] fields must be non-empty strings")
            else:
                ids.append(criterion["criterion_id"])
        if len(ids) != len(set(ids)):
            errors.append("acceptance criterion IDs must be unique")

    if "execution_limits" in task:
        limits = task["execution_limits"]
        limit_keys = {"max_calls", "max_input_tokens", "max_output_tokens", "max_elapsed_seconds"}
        if not isinstance(limits, dict) or limits.keys() - limit_keys:
            errors.append("execution_limits contains unsupported fields")
        elif any(not isinstance(value, int) or isinstance(value, bool) or value < 1 for value in limits.values()):
            errors.append("execution_limits values must be positive integers")
    return errors


def validate_project_profile(profile: Any) -> list[str]:
    """Validate the versioned runtime policy profile without external dependencies."""
    if not isinstance(profile, dict):
        return ["project profile must be an object"]
    required = {
        "profile_version", "project_id", "risk_tier", "data_classification",
        "approval_required", "optional_task_limits", "cost_reporting", "required_roles_by_risk",
    }
    errors: list[str] = []
    if profile.keys() - required:
        errors.append("project profile contains unsupported fields")
    if required - profile.keys():
        errors.append("project profile is missing required fields")
    if profile.get("profile_version") != 2 or isinstance(profile.get("profile_version"), bool):
        errors.append("profile_version must be 2")
    if not isinstance(profile.get("project_id"), str) or not profile.get("project_id", "").strip():
        errors.append("project_id must be a non-empty string")
    if not isinstance(profile.get("risk_tier"), str) or profile.get("risk_tier") not in RISK_TIERS:
        errors.append("project risk_tier is invalid")
    if not isinstance(profile.get("data_classification"), str) or profile.get("data_classification") not in DATA_CLASSES:
        errors.append("project data_classification is invalid")
    if profile.get("cost_reporting") != "on_demand":
        errors.append("cost_reporting must be on_demand")

    approvals = profile.get("approval_required")
    if (not isinstance(approvals, list) or any(not isinstance(item, str) or item not in PROFILE_APPROVALS for item in approvals)
            or len(approvals) != len(set(approvals))):
        errors.append("approval_required must contain unique supported categories")

    limit_keys = {"max_calls", "max_input_tokens", "max_output_tokens", "max_elapsed_seconds"}
    limits = profile.get("optional_task_limits")
    if not isinstance(limits, dict) or limits.keys() != limit_keys:
        errors.append("optional_task_limits must contain all four supported limit fields")
    elif any(value is not None and (not isinstance(value, int) or isinstance(value, bool) or value < 1)
             for value in limits.values()):
        errors.append("project task limits must be null or positive integers")

    by_risk = profile.get("required_roles_by_risk")
    if not isinstance(by_risk, dict) or by_risk.keys() != RISK_TIERS:
        errors.append("required_roles_by_risk must define routine, elevated, and critical")
    else:
        for risk, roles in by_risk.items():
            if (not isinstance(roles, list) or not roles or any(not isinstance(role, str) or role not in ROLES for role in roles)
                    or len(roles) != len(set(roles))):
                errors.append(f"required_roles_by_risk.{risk} must contain at least one unique supported role")
    return errors


def validate_agent_result(result: Any, task: dict[str, Any]) -> list[str]:
    """Check result identity, criterion coverage, and evidence references."""
    errors = validate_task_capsule(task)
    if errors:
        return ["invalid task capsule: " + error for error in errors]
    if not isinstance(result, dict):
        return ["agent result must be an object"]

    errors = []
    required = {"task_id", "agent", "status", "findings", "evidence", "criteria", "assumptions", "uncertainty", "risks"}
    extra_fields = required | {"files_changed", "checks_run", "council_position"}
    missing = sorted(required - result.keys())
    extra = sorted(result.keys() - extra_fields)
    if missing:
        errors.append("missing result fields: " + ", ".join(missing))
    if extra:
        errors.append("unsupported result fields: " + ", ".join(extra))
    if result.get("task_id") != task.get("task_id"):
        errors.append("result task_id does not match task capsule")
    if result.get("agent") != task.get("assignment_role"):
        errors.append("result agent does not match assigned role")
    status = result.get("status")
    if not isinstance(status, str) or status not in RESULT_STATUSES:
        errors.append("result status is invalid")
    for key in ("findings", "assumptions", "uncertainty", "risks"):
        if key in result:
            _string_list(result[key], key, errors)
    if "files_changed" in result:
        _string_list(result["files_changed"], "files_changed", errors)

    evidence = result.get("evidence")
    evidence_by_id: dict[str, dict[str, Any]] = {}
    if not isinstance(evidence, list):
        errors.append("evidence must be an array")
    else:
        for index, item in enumerate(evidence):
            fields = {"evidence_id", "claim", "source", "location", "verification"}
            allowed_evidence_fields = fields | {"observed_at_utc", "source_version"}
            if not isinstance(item, dict) or not fields.issubset(item):
                errors.append(f"evidence[{index}] is missing required fields")
                continue
            if item.keys() - allowed_evidence_fields:
                errors.append(f"evidence[{index}] contains unsupported fields")
            if any(not isinstance(item[k], str) or not item[k].strip() for k in fields):
                errors.append(f"evidence[{index}] fields must be non-empty strings")
                continue
            if any(key in item and not isinstance(item[key], str) for key in ("observed_at_utc", "source_version")):
                errors.append(f"evidence[{index}] optional fields must be strings")
            observed_at = item.get("observed_at_utc")
            if observed_at is not None:
                try:
                    valid_shape = isinstance(observed_at, str) and RFC3339_DATETIME.fullmatch(observed_at) is not None
                    parsed_time = dt.datetime.fromisoformat(observed_at.replace("Z", "+00:00")) if valid_shape else None
                except ValueError:
                    parsed_time = None
                if parsed_time is None or parsed_time.tzinfo is None:
                    errors.append(f"evidence[{index}] observed_at_utc must be an RFC 3339 date-time")
            if item["verification"] not in EVIDENCE_VERIFICATIONS:
                errors.append(f"evidence[{index}] verification is invalid")
            if item["evidence_id"] in evidence_by_id:
                errors.append(f"duplicate evidence_id: {item['evidence_id']}")
            evidence_by_id[item["evidence_id"]] = item

    criteria = result.get("criteria")
    criterion_by_id: dict[str, dict[str, Any]] = {}
    if not isinstance(criteria, list):
        errors.append("criteria must be an array")
    else:
        for index, item in enumerate(criteria):
            if not isinstance(item, dict) or not {"criterion_id", "status", "evidence_ids"}.issubset(item):
                errors.append(f"criteria[{index}] is missing required fields")
                continue
            criterion_id = item.get("criterion_id")
            if not isinstance(criterion_id, str) or not criterion_id.strip():
                errors.append(f"criteria[{index}] criterion_id must be a non-empty string")
                continue
            if criterion_id in criterion_by_id:
                errors.append(f"duplicate criterion result: {criterion_id}")
            criterion_by_id[criterion_id] = item
            if not isinstance(item.get("status"), str) or item["status"] not in CRITERION_STATUSES:
                errors.append(f"criteria[{index}] status is invalid")
            if _validate_evidence_refs(item.get("evidence_ids"), f"criterion {criterion_id}", evidence_by_id, errors):
                if item.get("status") == "pass" and not item.get("evidence_ids"):
                    errors.append(f"passing criterion {criterion_id} requires evidence")

    expected = {item["criterion_id"] for item in task["acceptance_criteria"] if isinstance(item, dict) and isinstance(item.get("criterion_id"), str)}
    actual = set(criterion_by_id)
    if actual != expected:
        errors.append("result criteria must cover every task acceptance criterion exactly once")
    if status == "COMPLETE" and (not expected or any(criterion_by_id.get(cid, {}).get("status") != "pass" for cid in expected)):
        errors.append("COMPLETE requires every task acceptance criterion to pass with evidence")
    if "checks_run" in result:
        checks = result["checks_run"]
        if not isinstance(checks, list):
            errors.append("checks_run must be an array")
        else:
            for index, check in enumerate(checks):
                check_status = check.get("status") if isinstance(check, dict) else None
                check_id = check.get("check_id") if isinstance(check, dict) else None
                if (not isinstance(check, dict) or check.keys() - {"check_id", "status", "evidence_ids"}
                        or not isinstance(check_id, str) or check_id not in task.get("allowed_check_ids", [])
                        or not isinstance(check_status, str) or check_status not in {"passed", "failed", "not_run"}):
                    errors.append(f"checks_run[{index}] is invalid")
                    continue
                if "evidence_ids" in check:
                    _validate_evidence_refs(check["evidence_ids"], f"checks_run[{index}]", evidence_by_id, errors)
    if "council_position" in result:
        pos = result["council_position"]
        pos_fields = {"proposed_option", "agreement_status", "rationale", "unresolved_objections", "evidence_ids"}
        if not isinstance(pos, dict) or pos.keys() != pos_fields:
            errors.append("council_position must contain proposed_option, agreement_status, rationale, unresolved_objections, and evidence_ids only")
        else:
            if not isinstance(pos.get("proposed_option"), str) or not pos["proposed_option"].strip():
                errors.append("council_position.proposed_option must be a non-empty string")
            agreement = pos.get("agreement_status")
            if not isinstance(agreement, str) or agreement not in COUNCIL_AGREEMENT_STATUSES:
                errors.append("council_position.agreement_status is invalid")
            if not isinstance(pos.get("rationale"), str) or not pos["rationale"].strip():
                errors.append("council_position.rationale must be a non-empty string")
            objections = pos.get("unresolved_objections")
            if not isinstance(objections, list) or any(not isinstance(item, str) or not item.strip() for item in objections):
                errors.append("council_position.unresolved_objections must be an array of non-empty strings")
            else:
                if agreement == "disagree" and not objections:
                    errors.append("council_position.unresolved_objections must be non-empty when disagreeing")
                if agreement == "agree" and objections:
                    errors.append("council_position.unresolved_objections must be empty when agreeing")
            if _validate_evidence_refs(pos.get("evidence_ids"), "council_position", evidence_by_id, errors):
                if status == "COMPLETE" and not pos.get("evidence_ids"):
                    errors.append("COMPLETE council_position requires verified evidence_ids")
    return errors
