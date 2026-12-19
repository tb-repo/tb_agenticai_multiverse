#!/usr/bin/env python3
"""Fail-closed role and workspace-scope guard for host adapters.

This library only helps when every provider tool call passes through it. It does
not sandbox code, restrict network access, or authenticate human approvals.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from contract_validation import validate_task_capsule


ROLE_OPERATIONS = {
    "Brahma": {"inspect", "search", "delegate_role", "reconcile", "request_human_decision"},
    "Saraswati": {"inspect", "search", "request_human_decision"},
    "Vishvakarma": {"inspect", "search", "propose_design", "request_human_decision"},
    "Vishnu": {"inspect", "search", "write_assigned_paths", "run_checks", "request_human_decision"},
    "Shiva": {"inspect", "search", "run_checks", "request_human_decision"},
    "Parvati": {"inspect", "search", "run_checks", "request_human_decision"},
}
PATH_OPERATIONS = {"inspect", "search", "write_assigned_paths", "run_checks"}


def _relative_path(root: Path, raw: str) -> Path:
    candidate = Path(raw)
    if candidate.is_absolute() or ".." in candidate.parts:
        raise ValueError("path must be relative and cannot contain '..'")
    resolved_root = root.resolve(strict=True)
    resolved = (resolved_root / candidate).resolve(strict=False)
    if not resolved.is_relative_to(resolved_root):
        raise ValueError("path escapes the workspace or follows a symlink outside it")
    return resolved


def path_is_within_scope(root: Path, target_raw: str, scope_raw: str) -> bool:
    """Check lexical scope while supporting explicitly marked new directories.

    Existing directories are directory scopes. A directory that does not exist
    yet must be written with a trailing slash or backslash to distinguish it
    from a single-file destination.
    """
    target = _relative_path(root, target_raw)
    scope = _relative_path(root, scope_raw)
    is_directory_scope = scope.is_dir() or scope_raw.endswith(("/", "\\"))
    return target == scope or (is_directory_scope and target.is_relative_to(scope))


def authorize_operation(task: dict[str, Any], operation: str, workspace_root: str | Path, path: str | None = None, check_id: str | None = None) -> dict[str, Any]:
    """Return an allow/deny decision for one host-mapped operation.

    This is a preflight check, not a lock: the host must also avoid path
    time-of-check/time-of-use races when it later opens or mutates a file.
    """
    if not isinstance(operation, str) or not operation:
        return {"allowed": False, "reason": "operation is missing or invalid"}
    errors = validate_task_capsule(task)
    if errors:
        return {"allowed": False, "reason": "invalid task capsule: " + "; ".join(errors)}
    role = task.get("assignment_role")
    if role not in ROLE_OPERATIONS:
        return {"allowed": False, "reason": "unknown or missing assigned role"}
    if operation not in ROLE_OPERATIONS[role]:
        return {"allowed": False, "reason": f"{role} is not permitted to perform {operation}"}
    if operation not in task.get("allowed_operations", []):
        return {"allowed": False, "reason": "operation is outside the approved task capsule"}
    if operation == "run_checks":
        allowed_checks = task.get("allowed_check_ids", [])
        if not isinstance(check_id, str) or not check_id or check_id not in allowed_checks:
            return {"allowed": False, "reason": "check ID is missing or not allowlisted for this task"}
    if operation == "request_human_decision":
        return {"allowed": True, "reason": "decision request only; this does not authorize execution"}
    if operation in PATH_OPERATIONS:
        if not path:
            return {"allowed": False, "reason": "a scoped path is required for this operation"}
        if not isinstance(path, str):
            return {"allowed": False, "reason": "path must be a workspace-relative string"}
        try:
            root = Path(workspace_root).resolve(strict=True)
            _relative_path(root, path)
            scopes = task.get("allowed_paths", [])
        except (OSError, ValueError, RuntimeError, TypeError) as exc:
            return {"allowed": False, "reason": str(exc)}
        for scope in scopes:
            if path_is_within_scope(root, path, scope):
                return {"allowed": True, "reason": "role, task operation, and path are within the task capsule"}
        return {"allowed": False, "reason": "path is outside the assigned scope"}
    return {"allowed": True, "reason": "role and task operation are within the task capsule"}


def main() -> int:
    import argparse
    import json
    import sys

    parser = argparse.ArgumentParser(description="Check one operation against a task capsule; this utility does not execute it.")
    parser.add_argument("--capsule", type=Path, required=True)
    parser.add_argument("--operation", required=True)
    parser.add_argument("--workspace", type=Path, default=Path.cwd())
    parser.add_argument("--path")
    parser.add_argument("--check-id")
    args = parser.parse_args()
    try:
        task = json.loads(args.capsule.read_text(encoding="utf-8"))
        decision = authorize_operation(task, args.operation, args.workspace, args.path, args.check_id)
    except (OSError, json.JSONDecodeError) as exc:
        print(json.dumps({"allowed": False, "reason": str(exc)}), file=sys.stderr)
        return 2
    print(json.dumps(decision, sort_keys=True))
    return 0 if decision["allowed"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
