"""Provider-neutral, local-first runtime kernel for bounded agent workflows.

Provider adapters implement ModelBackend. Tool handlers are trusted application
code and are invoked only through ToolBroker; model output never selects Python
callables, shell commands, or network destinations directly.
"""

from __future__ import annotations

import datetime as dt
import copy
import hashlib
import json
import re
import sqlite3
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping, Protocol, Sequence

from contract_validation import validate_agent_result, validate_project_profile, validate_task_capsule
from policy_gate import authorize_operation, path_is_within_scope
import usage_meter


TOOL_ID_PATTERN = re.compile(r"^[a-z][a-z0-9_.-]{0,63}$")
RISK_RANK = {"routine": 0, "elevated": 1, "critical": 2}
DATA_RANK = {"public": 0, "internal": 1, "confidential": 2, "restricted": 3}
MAX_TOOL_RESULT_BYTES = 256_000
MAX_MODEL_RESULT_BYTES = 512_000
MAX_MODEL_HISTORY_BYTES = 1_000_000
MAX_MODEL_REQUEST_BYTES = 2_000_000
DEFAULT_MAX_MODEL_TURNS = 16
MAX_COUNCIL_STEPS = 6
ROLE_MODEL_PROFILE_DEFAULTS = {
    "Brahma": "role_default", "Saraswati": "fast_low_cost",
    "Vishvakarma": "reasoning", "Vishnu": "coding",
    "Shiva": "fast_low_cost", "Parvati": "role_default",
}
FIVE_W_TWO_H_CORE = ("who", "what", "when", "where", "why", "how")
FIVE_W_TWO_H_DECISION = ("decision_requested", "options", "evidence_refs")
FIVE_W_TWO_H_OPTIONAL = ("how_much", "tradeoffs", "unresolved_risks")
FIVE_W_TWO_H_FIELDS = FIVE_W_TWO_H_CORE + FIVE_W_TWO_H_DECISION + FIVE_W_TWO_H_OPTIONAL


def validate_5w2h_brief(brief: Any) -> list[str]:
    """Validate a concise, fact-first 5W2H human-decision brief."""
    if not isinstance(brief, dict):
        return ["5W2H brief must be an object"]
    errors: list[str] = []
    extra = sorted(brief.keys() - set(FIVE_W_TWO_H_FIELDS))
    if extra:
        errors.append("unsupported 5W2H fields: " + ", ".join(extra))
    for field in FIVE_W_TWO_H_CORE + FIVE_W_TWO_H_DECISION:
        if field not in brief:
            errors.append(f"missing required 5W2H field: {field}")
    for field in FIVE_W_TWO_H_FIELDS:
        if field not in brief:
            continue
        value = brief[field]
        if field in FIVE_W_TWO_H_OPTIONAL and value is None:
            continue
        if field in {"options", "evidence_refs", "tradeoffs", "unresolved_risks"}:
            if not isinstance(value, list) or not value or any(not isinstance(item, str) or not item.strip() for item in value):
                errors.append(f"5W2H field {field} must be a non-empty list of non-empty strings")
            continue
        if field == "decision_requested":
            if not isinstance(value, str) or not value.strip():
                errors.append("5W2H field decision_requested must be a non-empty string")
            continue
        if isinstance(value, str):
            if not value.strip():
                errors.append(f"5W2H field {field} must be non-empty")
        elif isinstance(value, list) and value and all(isinstance(item, str) and item.strip() for item in value):
            continue
        else:
            errors.append(f"5W2H field {field} must be a non-empty string or list of non-empty strings")
    if "why" in brief and "how" in brief and brief["why"] == brief["how"]:
        errors.append("5W2H why (intent/cause) and how (execution) must stay distinct")
    return errors


def build_5w2h_brief(
    *,
    who: str | list[str],
    what: str | list[str],
    when: str | list[str],
    where: str | list[str],
    why: str | list[str],
    how: str | list[str],
    decision_requested: str,
    options: list[str],
    evidence_refs: list[str],
    how_much: str | list[str] | None = None,
    tradeoffs: list[str] | None = None,
    unresolved_risks: list[str] | None = None,
) -> dict[str, Any]:
    """Construct and validate a concise 5W2H brief for human approval gates."""
    brief: dict[str, Any] = {
        "who": who,
        "what": what,
        "when": when,
        "where": where,
        "why": why,
        "how": how,
        "decision_requested": decision_requested,
        "options": options,
        "evidence_refs": evidence_refs,
    }
    if how_much is not None:
        brief["how_much"] = how_much
    if tradeoffs is not None:
        brief["tradeoffs"] = tradeoffs
    if unresolved_risks is not None:
        brief["unresolved_risks"] = unresolved_risks
    errors = validate_5w2h_brief(brief)
    if errors:
        raise ValueError("; ".join(errors))
    return brief


class RuntimeErrorBase(Exception):
    """Base class for expected, user-visible runtime failures."""


class CapsuleRejected(RuntimeErrorBase):
    pass


class WorkflowRejected(RuntimeErrorBase):
    pass


class PolicyDenied(RuntimeErrorBase):
    pass


class ApprovalDenied(RuntimeErrorBase):
    pass


class ReplayRequiresReconciliation(RuntimeErrorBase):
    pass


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def digest_json(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def prepare_task_for_profile(task: dict[str, Any], profile: dict[str, Any]) -> dict[str, Any]:
    """Validate a task and clamp it to its project's risk, data, and limit policy."""
    errors = validate_task_capsule(task)
    if errors:
        raise CapsuleRejected("; ".join(errors))
    prepared = copy.deepcopy(task)
    if RISK_RANK[prepared["risk_tier"]] < RISK_RANK[profile["risk_tier"]]:
        raise CapsuleRejected("task risk tier is below the project profile baseline")
    if DATA_RANK[prepared["data_classification"]] < DATA_RANK[profile["data_classification"]]:
        raise CapsuleRejected("task data classification is below the project profile baseline")
    configured = profile["optional_task_limits"]
    task_limits = prepared.get("execution_limits", {})
    effective_limits: dict[str, int] = {}
    for name, profile_value in configured.items():
        task_value = task_limits.get(name)
        active = [value for value in (profile_value, task_value) if value is not None]
        if active:
            effective_limits[name] = min(active)
    if effective_limits:
        prepared["execution_limits"] = effective_limits
    return prepared


@dataclass(frozen=True)
class ModelReply:
    """Normalized provider response. Exactly one of tool call or final result is set."""

    kind: str
    request_id: str | None = None
    provider: str | None = None
    model: str | None = None
    usage: dict[str, Any] | None = None
    tool_id: str | None = None
    call_id: str | None = None
    arguments: dict[str, Any] | None = None
    result: dict[str, Any] | None = None
    error: str | None = None


@dataclass(frozen=True)
class PreparedModelRequest:
    """Exact canonical JSON body approved before a trusted adapter sends it."""

    request_id: str
    provider_id: str
    model_id: str
    payload_json: str


class ModelBackend(Protocol):
    """Adapter interface. Implementations receive no tool execution authority."""

    provider_id: str
    model_id: str

    def prepare_request(
        self,
        role: str,
        capsule: dict[str, Any],
        history: Sequence[dict[str, Any]],
        tools: Sequence[dict[str, Any]],
        request_id: str,
        limits: dict[str, int],
    ) -> PreparedModelRequest:
        """Prepare an outbound request without sending it."""

    def invoke(self, request: PreparedModelRequest) -> ModelReply:
        """Send precisely request.payload_json and return a normalized action."""


@dataclass(frozen=True)
class ApprovalRequest:
    task_id: str
    run_id: str
    role: str
    tool_id: str
    operation: str
    action_digest: str
    arguments: dict[str, Any]


class ApprovalService(Protocol):
    """Trusted host callback; approval is never inferred from agent output."""

    def approve(self, request: ApprovalRequest) -> bool:
        """Return a human or host-policy decision for this exact action request."""


ToolHandler = Callable[[dict[str, Any], str], Any]


@dataclass(frozen=True)
class ToolSpec:
    tool_id: str
    description: str
    operation: str
    handler: ToolHandler
    argument_types: dict[str, str]
    required_arguments: frozenset[str] = frozenset()
    path_argument: str | None = None
    check_id_argument: str | None = None
    allowed_roles: frozenset[str] = frozenset()
    requires_approval: bool = False
    max_result_bytes: int = MAX_TOOL_RESULT_BYTES

    def public_description(self) -> dict[str, Any]:
        return {
            "tool_id": self.tool_id,
            "description": self.description,
            "operation": self.operation,
            "arguments": dict(self.argument_types),
            "required_arguments": sorted(self.required_arguments),
        }

    def validate_arguments(self, arguments: Any) -> dict[str, Any]:
        if not isinstance(arguments, dict):
            raise PolicyDenied("tool arguments must be a JSON object")
        if arguments.keys() - self.argument_types.keys():
            raise PolicyDenied("tool arguments contain unsupported fields")
        missing = self.required_arguments - arguments.keys()
        if missing:
            raise PolicyDenied("tool arguments are missing required fields: " + ", ".join(sorted(missing)))
        type_checks: dict[str, Callable[[Any], bool]] = {
            "string": lambda value: isinstance(value, str),
            "integer": lambda value: isinstance(value, int) and not isinstance(value, bool),
            "number": lambda value: isinstance(value, (int, float)) and not isinstance(value, bool),
            "boolean": lambda value: isinstance(value, bool),
            "object": lambda value: isinstance(value, dict),
            "array": lambda value: isinstance(value, list),
        }
        for key, value in arguments.items():
            check = type_checks.get(self.argument_types[key])
            if check is None or not check(value):
                raise PolicyDenied(f"tool argument {key!r} has the wrong type")
        try:
            encoded = canonical_json(arguments).encode("utf-8")
        except (TypeError, ValueError) as exc:
            raise PolicyDenied("tool arguments must be JSON serializable") from exc
        if len(encoded) > 64_000:
            raise PolicyDenied("tool arguments exceed the configured size limit")
        return arguments


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, ToolSpec] = {}

    def register(self, spec: ToolSpec) -> None:
        if not TOOL_ID_PATTERN.fullmatch(spec.tool_id):
            raise ValueError("tool_id must be a lowercase stable identifier")
        if not spec.description.strip() or len(spec.description) > 500:
            raise ValueError("tool description must contain 1 to 500 characters")
        if spec.tool_id in self._tools:
            raise ValueError(f"tool already registered: {spec.tool_id}")
        if spec.operation not in {"inspect", "search", "propose_design", "write_assigned_paths", "run_checks"}:
            raise ValueError("registered tools may only map to explicit executable operations")
        if spec.operation in {"inspect", "search", "write_assigned_paths", "run_checks"} and not spec.path_argument:
            raise ValueError("workspace tools must declare a path_argument")
        if spec.operation == "run_checks" and not spec.check_id_argument:
            raise ValueError("run_checks tools must declare a check_id_argument")
        if spec.max_result_bytes < 1 or spec.max_result_bytes > MAX_TOOL_RESULT_BYTES:
            raise ValueError(f"max_result_bytes must be between 1 and {MAX_TOOL_RESULT_BYTES}")
        if not spec.allowed_roles:
            raise ValueError("tools must explicitly allow at least one role")
        self._tools[spec.tool_id] = spec

    def get(self, tool_id: str) -> ToolSpec:
        try:
            return self._tools[tool_id]
        except KeyError as exc:
            raise PolicyDenied("tool is not registered") from exc

    def for_role(self, role: str) -> list[dict[str, Any]]:
        return [spec.public_description() for spec in self._tools.values() if not spec.allowed_roles or role in spec.allowed_roles]


class RuntimeStore:
    """Local metadata-only run journal; never stores prompts, arguments, or results."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS runtime_runs (
                    run_id TEXT PRIMARY KEY,
                    task_id TEXT NOT NULL,
                    task_hash TEXT NOT NULL,
                    status TEXT NOT NULL,
                    started_utc TEXT NOT NULL,
                    updated_utc TEXT NOT NULL,
                    finished_utc TEXT
                );
                CREATE TABLE IF NOT EXISTS runtime_events (
                    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_id TEXT NOT NULL REFERENCES runtime_runs(run_id),
                    event_type TEXT NOT NULL,
                    role TEXT NOT NULL,
                    action_id TEXT,
                    resource_id TEXT,
                    status TEXT NOT NULL,
                    payload_hash TEXT,
                    duration_ms INTEGER,
                    occurred_utc TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS runtime_tool_actions (
                    run_id TEXT NOT NULL REFERENCES runtime_runs(run_id),
                    action_id TEXT NOT NULL,
                    tool_id TEXT NOT NULL,
                    arguments_hash TEXT NOT NULL,
                    status TEXT NOT NULL,
                    result_hash TEXT,
                    updated_utc TEXT NOT NULL,
                    PRIMARY KEY (run_id, action_id)
                );
                CREATE INDEX IF NOT EXISTS runtime_events_run_idx ON runtime_events(run_id, event_id);
                CREATE TRIGGER IF NOT EXISTS runtime_events_no_update
                BEFORE UPDATE ON runtime_events BEGIN SELECT RAISE(ABORT, 'runtime events are immutable'); END;
                CREATE TRIGGER IF NOT EXISTS runtime_events_no_delete
                BEFORE DELETE ON runtime_events BEGIN SELECT RAISE(ABORT, 'runtime events are immutable'); END;
            """)

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(self.path, timeout=30)
        try:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA journal_mode=WAL")
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def _now() -> str:
        return dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z")

    def start_run(self, task_id: str, task_hash: str, run_id: str | None = None) -> str:
        run_id = run_id or uuid.uuid4().hex
        now = self._now()
        try:
            with self._connect() as db:
                db.execute("INSERT INTO runtime_runs VALUES (?,?,?,?,?,?,NULL)", (run_id, task_id, task_hash, "running", now, now))
        except sqlite3.IntegrityError as exc:
            raise ReplayRequiresReconciliation("run_id already exists; inspect the journal before retrying") from exc
        return run_id

    def record_event(self, run_id: str, event_type: str, role: str, *, action_id: str | None = None,
                     resource_id: str | None = None, status: str, payload_hash: str | None = None,
                     duration_ms: int | None = None) -> None:
        with self._connect() as db:
            db.execute("""INSERT INTO runtime_events
                (run_id,event_type,role,action_id,resource_id,status,payload_hash,duration_ms,occurred_utc)
                VALUES (?,?,?,?,?,?,?,?,?)""",
                (run_id, event_type, role, action_id, resource_id, status, payload_hash, duration_ms, self._now()))

    def claim_tool_action(self, run_id: str, action_id: str, tool_id: str, arguments_hash: str) -> None:
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT tool_id,arguments_hash,status FROM runtime_tool_actions WHERE run_id=? AND action_id=?",
                             (run_id, action_id)).fetchone()
            if row:
                if row[0] != tool_id or row[1] != arguments_hash:
                    raise PolicyDenied("tool call ID was reused with different action data")
                raise ReplayRequiresReconciliation("tool action was already attempted; reconcile before any retry")
            db.execute("INSERT INTO runtime_tool_actions VALUES (?,?,?,?,?,?,?)",
                       (run_id, action_id, tool_id, arguments_hash, "started", None, self._now()))

    def finish_tool_action(self, run_id: str, action_id: str, status: str, result_hash: str | None) -> None:
        with self._connect() as db:
            db.execute("UPDATE runtime_tool_actions SET status=?,result_hash=?,updated_utc=? WHERE run_id=? AND action_id=?",
                       (status, result_hash, self._now(), run_id, action_id))

    def finish_run(self, run_id: str, status: str) -> None:
        allowed = {"complete", "blocked", "needs_input", "not_applicable", "failed", "turn_limit", "interrupted"}
        if status not in allowed:
            raise ValueError("invalid final run status")
        now = self._now()
        with self._connect() as db:
            db.execute("UPDATE runtime_runs SET status=?,updated_utc=?,finished_utc=? WHERE run_id=?",
                       (status, now, now, run_id))

    def incomplete_runs(self) -> list[dict[str, str]]:
        with self._connect() as db:
            rows = db.execute("SELECT run_id,task_id,status,started_utc,updated_utc FROM runtime_runs WHERE status='running' ORDER BY started_utc").fetchall()
        return [dict(zip(("run_id", "task_id", "status", "started_utc", "updated_utc"), row)) for row in rows]

    def has_event(self, run_id: str, event_type: str, status: str, payload_hash: str) -> bool:
        with self._connect() as db:
            row = db.execute(
                "SELECT 1 FROM runtime_events WHERE run_id=? AND event_type=? AND status=? AND payload_hash=? LIMIT 1",
                (run_id, event_type, status, payload_hash),
            ).fetchone()
        return row is not None

    def has_completed_run(self, run_id: str) -> bool:
        with self._connect() as db:
            row = db.execute(
                "SELECT 1 FROM runtime_runs WHERE run_id=? AND status='complete' LIMIT 1",
                (run_id,),
            ).fetchone()
        return row is not None

    def verify_completed_run(self, run_id: str, task_id: str, role: str, result_hash: str) -> bool:
        with self._connect() as db:
            run_row = db.execute(
                "SELECT 1 FROM runtime_runs WHERE run_id=? AND task_id=? AND status='complete' LIMIT 1",
                (run_id, task_id),
            ).fetchone()
            if run_row is None:
                return False
            event_row = db.execute(
                "SELECT 1 FROM runtime_events WHERE run_id=? AND event_type='run_finished' AND role=? AND status='complete' AND payload_hash=? LIMIT 1",
                (run_id, role, result_hash),
            ).fetchone()
        return event_row is not None

    def has_approved_event(self, run_id: str, payload_hash: str) -> bool:
        return self.has_event(run_id, "approval", "approved", payload_hash)


@dataclass
class RunOutcome:
    run_id: str
    status: str
    result: dict[str, Any] | None
    errors: list[str]
    model_turns: int
    tool_calls: int
    usage_capture_errors: int


class ToolBroker:
    def __init__(self, workspace: Path, registry: ToolRegistry, store: RuntimeStore,
                 project_profile: dict[str, Any], usage_db: Path,
                 approval_service: ApprovalService | None = None) -> None:
        profile_errors = validate_project_profile(project_profile)
        if profile_errors:
            raise ValueError("invalid project profile: " + "; ".join(profile_errors))
        if usage_db is None:
            raise ValueError("usage_db must be configured; missing capture is recorded, never assumed complete")
        self.workspace = Path(workspace).resolve(strict=True)
        self.registry = registry
        self.store = store
        self.approval_service = approval_service
        self.usage_db = usage_db
        self.project_profile = copy.deepcopy(project_profile)
        self.project_id = project_profile["project_id"].strip()
        self.usage_capture_errors = 0
        self._in_memory_results: dict[tuple[str, str], tuple[str, str, Any]] = {}
        self._active_runs: dict[str, tuple[str, str, frozenset[str]]] = {}

    def _register_run(self, run_id: str, task_id: str, task_hash: str, roles: set[str]) -> None:
        self._active_runs[run_id] = (task_id, task_hash, frozenset(roles))

    def _clear_run(self, run_id: str) -> None:
        self._active_runs.pop(run_id, None)

    def descriptions_for(self, role: str) -> list[dict[str, Any]]:
        return self.registry.for_role(role)

    def request_category_approval(self, category: str, task: dict[str, Any], run_id: str,
                                  role: str, action_id: str, resource_id: str,
                                  details: dict[str, Any], *, force: bool = False) -> bool:
        """Apply configured category approval for host-specific consequential actions."""
        if category not in {"scope_change", "material_architecture_decision", "security_risk_acceptance",
                            "external_data_disclosure", "destructive_action", "production_release",
                            "merge", "spend", "permission_change", "residual_critical_risk"}:
            raise ValueError("unsupported project approval category")
        if not force and category not in self.project_profile["approval_required"]:
            return True
        action_digest = digest_json({"task_id": task["task_id"], "role": role,
                                     "category": category, "action_id": action_id,
                                     "resource_id": resource_id, "details": details})
        if self.approval_service is None:
            self.store.record_event(run_id, "approval", role, action_id=action_id,
                                    resource_id=resource_id, status="unavailable",
                                    payload_hash=action_digest)
            return False
        request = ApprovalRequest(task["task_id"], run_id, role, resource_id,
                                  category, action_digest, copy.deepcopy(details))
        try:
            approved = self.approval_service.approve(request)
        except Exception:
            self.store.record_event(run_id, "approval", role, action_id=action_id,
                                    resource_id=resource_id, status="unavailable",
                                    payload_hash=action_digest)
            return False
        unchanged = digest_json(request.arguments) == digest_json(details)
        if approved is not True or not unchanged:
            self.store.record_event(run_id, "approval", role, action_id=action_id,
                                    resource_id=resource_id, status="denied",
                                    payload_hash=action_digest)
            return False
        self.store.record_event(run_id, "approval", role, action_id=action_id,
                                resource_id=resource_id, status="approved",
                                payload_hash=action_digest)
        return True

    def execute(self, task: dict[str, Any], run_id: str, call: dict[str, Any]) -> Any:
        if not isinstance(call, dict) or set(call) != {"tool_id", "call_id", "arguments"}:
            raise PolicyDenied("tool request must contain tool_id, call_id, and arguments only")
        tool_id, call_id = call["tool_id"], call["call_id"]
        if not isinstance(tool_id, str) or not isinstance(call_id, str) or not call_id.strip():
            raise PolicyDenied("tool_id and call_id must be non-empty strings")
        try:
            task = prepare_task_for_profile(task, self.project_profile)
        except CapsuleRejected as exc:
            raise PolicyDenied(str(exc)) from exc
        role = task["assignment_role"]
        active = self._active_runs.get(run_id)
        if (active is None or active[0] != task["task_id"] or active[1] != digest_json(task)
                or role not in active[2]):
            raise PolicyDenied("tool request is not bound to an active, profile-validated runtime assignment")
        self._record_usage(task, run_id, role, tool_id, call_id)
        spec = self.registry.get(tool_id)
        if spec.allowed_roles and role not in spec.allowed_roles:
            raise PolicyDenied("tool is not available to the assigned role")
        arguments = spec.validate_arguments(call["arguments"])
        path = arguments.get(spec.path_argument) if spec.path_argument else None
        check_id = arguments.get(spec.check_id_argument) if spec.check_id_argument else None
        decision = authorize_operation(task, spec.operation, self.workspace,
                                       path=path if isinstance(path, str) else None,
                                       check_id=check_id if isinstance(check_id, str) else None)
        if not decision["allowed"]:
            self.store.record_event(run_id, "tool_denied", role, action_id=call_id, resource_id=tool_id,
                                    status="denied", payload_hash=digest_json(arguments))
            raise PolicyDenied(decision["reason"])

        action_digest = digest_json({"task_id": task["task_id"], "role": role, "tool_id": tool_id, "arguments": arguments})
        profile_requires_write_approval = (
            spec.operation == "write_assigned_paths"
            and "destructive_action" in self.project_profile["approval_required"]
        )
        if spec.requires_approval or profile_requires_write_approval or task["risk_tier"] in {"elevated", "critical"}:
            if self.approval_service is None:
                self.store.record_event(run_id, "approval", role, action_id=call_id, resource_id=tool_id,
                                        status="unavailable", payload_hash=action_digest)
                raise ApprovalDenied("this tool requires a trusted approval service")
            request = ApprovalRequest(task["task_id"], run_id, role, tool_id, spec.operation, action_digest, copy.deepcopy(arguments))
            try:
                approval = self.approval_service.approve(request)
            except Exception as exc:
                self.store.record_event(run_id, "approval", role, action_id=call_id, resource_id=tool_id,
                                        status="unavailable", payload_hash=action_digest)
                raise ApprovalDenied("human approval was unavailable") from exc
            if approval is not True:
                self.store.record_event(run_id, "approval", role, action_id=call_id, resource_id=tool_id,
                                        status="denied", payload_hash=action_digest)
                raise ApprovalDenied("human approval was denied or unavailable")
            if digest_json({"task_id": task["task_id"], "role": role, "tool_id": tool_id,
                            "arguments": request.arguments}) != action_digest:
                raise ApprovalDenied("approval request was modified; action rejected")
            self.store.record_event(run_id, "approval", role, action_id=call_id, resource_id=tool_id,
                                    status="approved", payload_hash=action_digest)

        cache_key = (run_id, call_id)
        arguments_hash = digest_json(arguments)
        if cache_key in self._in_memory_results:
            cached_tool, cached_hash, cached_result = self._in_memory_results[cache_key]
            if cached_tool != tool_id or cached_hash != arguments_hash:
                raise PolicyDenied("tool call ID was reused with different action data")
            return cached_result
        self.store.claim_tool_action(run_id, call_id, tool_id, arguments_hash)
        started = time.monotonic()
        try:
            result = spec.handler(dict(arguments), call_id)
            try:
                serialized = canonical_json(result)
            except (TypeError, ValueError) as exc:
                raise RuntimeErrorBase("tool result must be JSON serializable") from exc
            if len(serialized.encode("utf-8")) > spec.max_result_bytes:
                raise RuntimeErrorBase("tool result exceeds the configured size limit")
            result_hash = hashlib.sha256(serialized.encode("utf-8")).hexdigest()
            self.store.finish_tool_action(run_id, call_id, "succeeded", result_hash)
            self.store.record_event(run_id, "tool_call", role, action_id=call_id, resource_id=tool_id,
                                    status="succeeded", payload_hash=digest_json(arguments),
                                    duration_ms=int((time.monotonic() - started) * 1000))
            self._in_memory_results[cache_key] = (tool_id, arguments_hash, result)
            return result
        except Exception:
            self.store.finish_tool_action(run_id, call_id, "failed", None)
            self.store.record_event(run_id, "tool_call", role, action_id=call_id, resource_id=tool_id,
                                    status="failed", payload_hash=digest_json(arguments),
                                    duration_ms=int((time.monotonic() - started) * 1000))
            raise

    def _record_usage(self, task: dict[str, Any], run_id: str, role: str, tool_id: str, call_id: str) -> None:
        if self.usage_db is None:
            return
        now = dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z")
        event = {
            "event_id": usage_meter.event_id_for_action(self.project_id, run_id, "tool", call_id),
            "project_id": self.project_id, "response_id": run_id,
            "action_id": call_id, "action_type": "tool", "agent": role,
            "provider": "local-runtime", "model": tool_id, "rate_key": "not_applicable",
            "timestamp_utc": now, "usage_status": "not_applicable",
        }
        try:
            usage_meter.record_event(event, self.usage_db)
        except Exception as exc:
            # Cost/usage reporting does not gate the work; metadata journal remains.
            self.usage_capture_errors += 1
            self.store.record_event(run_id, "usage_capture", role, action_id=call_id,
                                    resource_id=tool_id, status="incomplete",
                                    payload_hash=digest_json({"error_type": type(exc).__name__}))


class AgentRuntime:
    def __init__(self, workspace: Path, store: RuntimeStore, registry: ToolRegistry,
                 project_profile: dict[str, Any], usage_db: Path,
                 approval_service: ApprovalService | None = None,
                 max_model_turns: int = DEFAULT_MAX_MODEL_TURNS) -> None:
        if max_model_turns < 1:
            raise ValueError("max_model_turns must be positive")
        profile_errors = validate_project_profile(project_profile)
        if profile_errors:
            raise ValueError("invalid project profile: " + "; ".join(profile_errors))
        self.project_profile = copy.deepcopy(project_profile)
        self.store = store
        self.broker = ToolBroker(workspace, registry, store, self.project_profile, usage_db, approval_service)
        self.max_model_turns = max_model_turns

    def _prepare_task(self, task: dict[str, Any]) -> dict[str, Any]:
        return prepare_task_for_profile(task, self.project_profile)

    @staticmethod
    def _select_backend(task: dict[str, Any], backend: ModelBackend | Mapping[str, ModelBackend]) -> ModelBackend:
        role = task.get("assignment_role")
        risk_tier = task.get("risk_tier")
        requested_profile = task.get("model_profile")
        if role == "Shiva" and risk_tier == "critical":
            if requested_profile not in {None, "role_default", "independent_verification"}:
                raise CapsuleRejected("critical Shiva steps must use the independent_verification profile")
            if not isinstance(backend, Mapping):
                raise CapsuleRejected("critical Shiva steps require a profile-to-backend mapping")
            profile = "independent_verification"
        else:
            profile = requested_profile or ROLE_MODEL_PROFILE_DEFAULTS.get(role, "role_default")
            if role == "Shiva" and risk_tier == "elevated":
                profile = requested_profile or "independent_verification"
            elif role == "Parvati" and risk_tier in {"elevated", "critical"}:
                profile = requested_profile or "security_review"
        if isinstance(backend, Mapping):
            selected = backend.get(profile)
            if selected is None:
                raise CapsuleRejected(f"no backend is configured for model profile {profile}")
            return selected
        return backend

    def run(self, task: dict[str, Any], backend: ModelBackend | Mapping[str, ModelBackend],
            prior_results: Sequence[dict[str, Any]] = (), run_id: str | None = None) -> RunOutcome:
        task = self._prepare_task(task)
        selected_backend = self._select_backend(task, backend)
        if (task["assignment_role"] in {"Shiva", "Parvati"}
                and task["risk_tier"] in {"elevated", "critical"}):
            # Direct callers do not provide trustworthy provenance for arbitrary
            # prior results. Reviewers must inspect evidence independently.
            prior_results = ()
        required_roles = {
            role
            for tier, roles in self.project_profile["required_roles_by_risk"].items()
            if RISK_RANK[tier] <= RISK_RANK[task["risk_tier"]]
            for role in roles
        }
        if len(required_roles) > 1:
            raise WorkflowRejected("project profile requires a multi-role workflow; use WorkflowOrchestrator")
        if required_roles and task["assignment_role"] not in required_roles:
            raise WorkflowRejected("task role does not match the project profile's required role")
        return self._run_prepared(task, selected_backend, prior_results, run_id, active_roles={task["assignment_role"]})

    def _run_prepared(self, task: dict[str, Any], backend: ModelBackend,
                      prior_results: Sequence[dict[str, Any]], run_id: str | None,
                      workflow_budget: dict[str, Any] | None = None,
                      active_roles: set[str] | None = None) -> RunOutcome:
        task = copy.deepcopy(task)
        task_hash = digest_json(task)
        run_id = self.store.start_run(task["task_id"], task_hash, run_id)
        role = task["assignment_role"]
        self.broker._register_run(run_id, task["task_id"], task_hash, active_roles or {role})
        history: list[dict[str, Any]] = [{"type": "prior_result", "result": copy.deepcopy(item)} for item in prior_results]
        tool_calls = model_turns = usage_errors = 0
        limits = task.get("execution_limits") or {}
        started_run = time.monotonic()
        input_tokens_used = output_tokens_used = 0
        try:
            self.store.record_event(run_id, "run_started", role, status="running", payload_hash=task_hash)
            configured_calls = limits.get("max_calls")
            turn_limit = min(self.max_model_turns, configured_calls) if configured_calls else self.max_model_turns
            for _ in range(turn_limit):
                if (workflow_budget is not None and "max_calls" in workflow_budget["limits"]
                        and workflow_budget["calls"] >= workflow_budget["limits"]["max_calls"]):
                    self.store.finish_run(run_id, "turn_limit")
                    return RunOutcome(run_id, "turn_limit", None, ["parent workflow call limit reached"], model_turns, tool_calls, usage_errors)
                remaining: dict[str, int] = {}
                if "max_input_tokens" in limits:
                    remaining["max_input_tokens"] = limits["max_input_tokens"] - input_tokens_used
                if "max_output_tokens" in limits:
                    remaining["max_output_tokens"] = limits["max_output_tokens"] - output_tokens_used
                if "max_elapsed_seconds" in limits:
                    remaining["max_elapsed_seconds"] = limits["max_elapsed_seconds"] - int(time.monotonic() - started_run)
                if workflow_budget is not None:
                    parent_limits = workflow_budget["limits"]
                    for name, used_key in (("max_input_tokens", "input_tokens"), ("max_output_tokens", "output_tokens")):
                        if name in parent_limits:
                            parent_remaining = parent_limits[name] - workflow_budget[used_key]
                            remaining[name] = min(remaining.get(name, parent_remaining), parent_remaining)
                    if "max_elapsed_seconds" in parent_limits:
                        parent_remaining = int(workflow_budget["deadline"] - time.monotonic())
                        remaining["max_elapsed_seconds"] = min(remaining.get("max_elapsed_seconds", parent_remaining), parent_remaining)
                if any(value <= 0 for value in remaining.values()):
                    self.store.finish_run(run_id, "turn_limit")
                    return RunOutcome(run_id, "turn_limit", None, ["configured execution limit reached"], model_turns, tool_calls, usage_errors)
                request_id = uuid.uuid4().hex
                started = time.monotonic()
                try:
                    history_size = len(canonical_json(history).encode("utf-8"))
                except (TypeError, ValueError):
                    history_size = MAX_MODEL_HISTORY_BYTES + 1
                if history_size > MAX_MODEL_HISTORY_BYTES:
                    self.store.finish_run(run_id, "blocked")
                    return RunOutcome(run_id, "blocked", None, ["model history exceeds the configured size limit"], model_turns, tool_calls, usage_errors)
                if not isinstance(getattr(backend, "provider_id", None), str) or not backend.provider_id.strip() or not isinstance(getattr(backend, "model_id", None), str) or not backend.model_id.strip():
                    self.store.finish_run(run_id, "blocked")
                    return RunOutcome(run_id, "blocked", None, ["backend provider and model identifiers are required"], model_turns, tool_calls, usage_errors)
                try:
                    prepared = backend.prepare_request(role, copy.deepcopy(task), copy.deepcopy(history),
                                                       copy.deepcopy(self.broker.descriptions_for(role)), request_id, remaining)
                except Exception as exc:
                    self.store.record_event(run_id, "model_prepare", role, action_id=request_id,
                                            resource_id=backend.model_id, status="failed",
                                            payload_hash=digest_json({"error_type": type(exc).__name__}))
                    self.store.finish_run(run_id, "failed")
                    return RunOutcome(run_id, "failed", None, ["model request preparation failed"], model_turns, tool_calls, usage_errors)
                if not self._valid_prepared_request(prepared, request_id, backend):
                    self.store.record_event(run_id, "model_prepare", role, action_id=request_id,
                                            resource_id=backend.model_id, status="malformed")
                    self.store.finish_run(run_id, "blocked")
                    return RunOutcome(run_id, "blocked", None, ["backend prepared an invalid or oversized request"], model_turns, tool_calls, usage_errors)
                if not self._approve_model_request(task, run_id, role, prepared):
                    self.store.finish_run(run_id, "blocked")
                    return RunOutcome(run_id, "blocked", None, ["external model disclosure approval was denied or unavailable"], model_turns, tool_calls, usage_errors)
                try:
                    reply = backend.invoke(prepared)
                except Exception as exc:
                    model_turns += 1
                    if workflow_budget is not None:
                        workflow_budget["calls"] += 1
                    if not self._record_model_usage(task, run_id, role, backend, request_id, None):
                        usage_errors += 1
                    self.store.record_event(run_id, "model_call", role, action_id=request_id,
                                            resource_id=getattr(backend, "model_id", "unknown"), status="failed",
                                            payload_hash=digest_json({"error_type": type(exc).__name__}),
                                            duration_ms=int((time.monotonic() - started) * 1000))
                    self.store.finish_run(run_id, "failed")
                    return RunOutcome(run_id, "failed", None, ["model backend failed"], model_turns, tool_calls, usage_errors)
                if workflow_budget is not None:
                    workflow_budget["calls"] += 1
                if not isinstance(reply, ModelReply):
                    model_turns += 1
                    if not self._record_model_usage(task, run_id, role, backend, request_id, None):
                        usage_errors += 1
                    self.store.record_event(run_id, "model_call", role, action_id=request_id,
                                            resource_id=getattr(backend, "model_id", "unknown"), status="malformed",
                                            payload_hash=digest_json({"reply_type": type(reply).__name__}))
                    self.store.finish_run(run_id, "blocked")
                    return RunOutcome(run_id, "blocked", None, ["provider returned a malformed response"], model_turns, tool_calls, usage_errors)
                model_turns += 1
                action_id = prepared.request_id
                usage_ok = self._record_model_usage(task, run_id, role, backend, action_id, reply)
                if not usage_ok:
                    usage_errors += 1
                if reply.request_id is not None and reply.request_id != prepared.request_id:
                    self.store.finish_run(run_id, "blocked")
                    self.store.record_event(run_id, "model_identity", role, action_id=prepared.request_id,
                                            status="request_id_mismatch")
                    return RunOutcome(run_id, "blocked", None, ["provider response does not match the approved request ID"], model_turns, tool_calls, usage_errors)
                if ((reply.provider is not None and reply.provider != prepared.provider_id)
                        or (reply.model is not None and reply.model != prepared.model_id)):
                    self.store.finish_run(run_id, "blocked")
                    self.store.record_event(run_id, "model_identity", role, action_id=action_id,
                                            status="mismatch", payload_hash=digest_json({"provider": reply.provider, "model": reply.model}))
                    return RunOutcome(run_id, "blocked", None, ["provider returned an unapproved model identity"], model_turns, tool_calls, usage_errors)
                self.store.record_event(run_id, "model_call", role, action_id=action_id,
                                        resource_id=reply.model or getattr(backend, "model_id", "unknown"),
                                        status="returned", payload_hash=digest_json({"kind": reply.kind}),
                                        duration_ms=int((time.monotonic() - started) * 1000))
                if (("max_elapsed_seconds" in limits and time.monotonic() - started_run > limits["max_elapsed_seconds"])
                        or (workflow_budget is not None and "max_elapsed_seconds" in workflow_budget["limits"]
                            and time.monotonic() >= workflow_budget["deadline"])):
                    self.store.finish_run(run_id, "turn_limit")
                    return RunOutcome(run_id, "turn_limit", None, ["configured elapsed-time limit reached"], model_turns, tool_calls, usage_errors)
                usage = reply.usage if isinstance(reply.usage, dict) else {}
                measured = (usage.get("input_tokens"), usage.get("output_tokens"))
                measured_known = all(isinstance(value, int) and not isinstance(value, bool) and value >= 0 for value in measured)
                if measured_known:
                    input_tokens_used += measured[0]
                    output_tokens_used += measured[1]
                    if workflow_budget is not None:
                        workflow_budget["input_tokens"] += measured[0]
                        workflow_budget["output_tokens"] += measured[1]
                parent_token_limited = workflow_budget is not None and any(
                    key in workflow_budget["limits"] for key in ("max_input_tokens", "max_output_tokens"))
                if ("max_input_tokens" in limits or "max_output_tokens" in limits or parent_token_limited):
                    if not measured_known:
                        self.store.finish_run(run_id, "turn_limit")
                        return RunOutcome(run_id, "turn_limit", None, ["token limit cannot be enforced because provider usage is unavailable"], model_turns, tool_calls, usage_errors)
                    if (input_tokens_used > limits.get("max_input_tokens", input_tokens_used)
                            or output_tokens_used > limits.get("max_output_tokens", output_tokens_used)
                            or (workflow_budget is not None and
                                (workflow_budget["input_tokens"] > workflow_budget["limits"].get("max_input_tokens", workflow_budget["input_tokens"])
                                 or workflow_budget["output_tokens"] > workflow_budget["limits"].get("max_output_tokens", workflow_budget["output_tokens"])) )):
                        self.store.finish_run(run_id, "turn_limit")
                        return RunOutcome(run_id, "turn_limit", None, ["configured token limit reached"], model_turns, tool_calls, usage_errors)
                if reply.kind == "error":
                    error_code = reply.error if isinstance(reply.error, str) and re.fullmatch(r"[a-z0-9_]{1,80}", reply.error) else "provider_error"
                    if error_code == "provider_refusal":
                        status = "blocked"
                        message = "provider refused the request"
                    elif error_code == "provider_incomplete_max_output_tokens":
                        status = "turn_limit"
                        message = "provider response reached the configured output-token limit"
                    elif error_code.startswith(("provider_malformed", "provider_missing", "provider_empty", "provider_multiple")):
                        status = "blocked"
                        message = "provider returned an invalid response"
                    else:
                        status = "failed"
                        message = "provider response was incomplete or failed"
                    self.store.record_event(
                        run_id, "provider_error", role, action_id=action_id,
                        resource_id=reply.model or getattr(backend, "model_id", "unknown"),
                        status=error_code, payload_hash=digest_json({"provider_error": error_code}),
                    )
                    self.store.finish_run(run_id, status)
                    return RunOutcome(run_id, status, None, [message], model_turns, tool_calls, usage_errors)
                if reply.kind == "final":
                    try:
                        result_size = len(canonical_json(reply.result).encode("utf-8"))
                    except (TypeError, ValueError):
                        result_size = MAX_MODEL_RESULT_BYTES + 1
                    if result_size > MAX_MODEL_RESULT_BYTES:
                        self.store.finish_run(run_id, "blocked")
                        return RunOutcome(run_id, "blocked", None, ["model result exceeds the configured size limit"], model_turns, tool_calls, usage_errors)
                    result_errors = validate_agent_result(reply.result, task)
                    if result_errors:
                        self.store.finish_run(run_id, "blocked")
                        self.store.record_event(run_id, "result_validation", role, status="rejected",
                                                payload_hash=digest_json(result_errors))
                        return RunOutcome(run_id, "blocked", None, result_errors, model_turns, tool_calls, usage_errors)
                    status = reply.result["status"].lower()
                    self.store.finish_run(run_id, status if status in {"complete", "blocked", "needs_input", "not_applicable"} else "failed")
                    self.store.record_event(run_id, "run_finished", role, status=status,
                                            payload_hash=digest_json(reply.result))
                    return RunOutcome(run_id, status, reply.result, [], model_turns, tool_calls, usage_errors)
                if reply.kind != "tool_call" or not reply.tool_id or not reply.call_id or not isinstance(reply.arguments, dict):
                    self.store.finish_run(run_id, "blocked")
                    return RunOutcome(run_id, "blocked", None, ["provider returned a malformed action"], model_turns, tool_calls, usage_errors)
                tool_calls += 1
                usage_errors_before = self.broker.usage_capture_errors
                try:
                    tool_result = self.broker.execute(task, run_id, {
                        "tool_id": reply.tool_id, "call_id": reply.call_id, "arguments": reply.arguments,
                    })
                    history.append({"type": "tool_result", "call_id": reply.call_id, "tool_id": reply.tool_id, "status": "ok", "data": tool_result})
                except (PolicyDenied, ApprovalDenied, ReplayRequiresReconciliation) as exc:
                    self.store.finish_run(run_id, "blocked")
                    return RunOutcome(run_id, "blocked", None, [str(exc)], model_turns, tool_calls, usage_errors)
                except Exception as exc:
                    # Do not expose stack traces, paths, or tool internals to the model.
                    history.append({"type": "tool_result", "call_id": reply.call_id, "tool_id": reply.tool_id,
                                    "status": "error", "error_type": type(exc).__name__})
                finally:
                    usage_errors += self.broker.usage_capture_errors - usage_errors_before
            self.store.finish_run(run_id, "turn_limit")
            return RunOutcome(run_id, "turn_limit", None, ["configured model-turn limit reached"], model_turns, tool_calls, usage_errors)
        except BaseException:
            self.store.finish_run(run_id, "interrupted")
            raise
        finally:
            self.broker._clear_run(run_id)

    def _approve_model_request(self, task: dict[str, Any], run_id: str, role: str,
                               prepared: PreparedModelRequest) -> bool:
        if "external_data_disclosure" not in self.project_profile["approval_required"]:
            return True
        details = {
            "provider": prepared.provider_id,
            "model": prepared.model_id,
            "data_classification": task["data_classification"],
            "request_id": prepared.request_id,
            "payload_json": prepared.payload_json,
            "payload_sha256": hashlib.sha256(prepared.payload_json.encode("utf-8")).hexdigest(),
        }
        return self.broker.request_category_approval(
            "external_data_disclosure", task, run_id, role, prepared.request_id,
            f"model:{prepared.provider_id}/{prepared.model_id}", details,
        )

    @staticmethod
    def _valid_prepared_request(prepared: Any, request_id: str, backend: ModelBackend) -> bool:
        if not isinstance(prepared, PreparedModelRequest):
            return False
        if (prepared.request_id != request_id or prepared.provider_id != backend.provider_id
                or prepared.model_id != backend.model_id or not isinstance(prepared.payload_json, str)):
            return False
        try:
            if len(prepared.payload_json.encode("utf-8")) > MAX_MODEL_REQUEST_BYTES:
                return False
            parsed = json.loads(prepared.payload_json)
            return isinstance(parsed, dict) and canonical_json(parsed) == prepared.payload_json
        except (UnicodeEncodeError, json.JSONDecodeError, TypeError, ValueError):
            return False

    def _record_model_usage(self, task: dict[str, Any], run_id: str, role: str,
                            backend: ModelBackend, action_id: str, reply: ModelReply | None) -> bool:
        usage = reply.usage if reply and isinstance(reply.usage, dict) else {}
        counts = [usage.get(name) for name in ("input_tokens", "cached_input_tokens", "output_tokens")]
        valid_fields = [isinstance(value, int) and not isinstance(value, bool) and value >= 0 for value in counts]
        complete = all(valid_fields)
        any_counts = any(value is not None for value in counts)
        status = "complete" if complete else ("partial" if any_counts else "unavailable")
        provider = reply.provider if reply and isinstance(reply.provider, str) else getattr(backend, "provider_id", "unknown-provider")
        model = reply.model if reply and isinstance(reply.model, str) else getattr(backend, "model_id", "unknown-model")
        project_id = self.broker.project_id
        event = {
            "event_id": usage_meter.event_id_for_action(project_id, run_id, "model", action_id),
            "project_id": project_id, "response_id": run_id, "action_id": action_id,
            "action_type": "model", "agent": role, "provider": provider, "model": model,
            "rate_key": str(usage.get("rate_key", "standard")),
            "timestamp_utc": dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z"),
            "usage_status": status,
            "input_tokens": counts[0] if valid_fields[0] else None,
            "cached_input_tokens": counts[1] if valid_fields[1] else None,
            "output_tokens": counts[2] if valid_fields[2] else None,
        }
        if isinstance(usage.get("provider_reported_cost_usd"), str):
            event["provider_reported_cost_usd"] = usage["provider_reported_cost_usd"]
        if self.broker.usage_db is not None:
            try:
                usage_meter.record_event(event, self.broker.usage_db)
            except Exception as exc:
                self.store.record_event(run_id, "usage_capture", role, action_id=action_id,
                                        resource_id=model, status="incomplete",
                                        payload_hash=digest_json({"error_type": type(exc).__name__}))
                return False
        return True


@dataclass
class WorkflowOutcome:
    status: str
    steps: list[RunOutcome]
    usage_report: dict[str, Any] | None = None

    @property
    def run_ids(self) -> list[str]:
        return [step.run_id for step in self.steps]


@dataclass
class CouncilOutcome:
    status: str
    round1: list[RunOutcome]
    round2: list[RunOutcome]
    disagreements: list[str]
    needs_human_gate: bool
    human_approved: bool | None
    brief_5w2h: dict[str, Any] | None
    parent_task_digest: str
    brief_digest: str | None = None
    approval_run_id: str | None = None
    council_run_id: str | None = None
    consensus_digest: str | None = None
    usage_totals: dict[str, int] | None = None
    usage_report: dict[str, Any] | None = None

    @property
    def run_ids(self) -> list[str]:
        return [outcome.run_id for outcome in (*self.round1, *self.round2)]


class WorkflowOrchestrator:
    """Deterministic workflow and 2-round read-only Design Council controller."""

    def __init__(self, runtime: AgentRuntime) -> None:
        self.runtime = runtime

    @staticmethod
    def _budget_exhausted(parent_limits: dict[str, Any], workflow_budget: dict[str, Any]) -> bool:
        return (
            ("max_calls" in parent_limits and workflow_budget["calls"] >= parent_limits["max_calls"])
            or ("max_input_tokens" in parent_limits and workflow_budget["input_tokens"] >= parent_limits["max_input_tokens"])
            or ("max_output_tokens" in parent_limits and workflow_budget["output_tokens"] >= parent_limits["max_output_tokens"])
            or ("max_elapsed_seconds" in parent_limits and time.monotonic() >= workflow_budget["deadline"])
        )

    @staticmethod
    def _new_budget(limits: dict[str, Any], prior_totals: dict[str, int] | None = None) -> dict[str, Any]:
        prior = prior_totals or {}
        elapsed_seconds = max(0.0, prior.get("elapsed_ms", 0) / 1000.0)
        deadline = (
            time.monotonic() + limits["max_elapsed_seconds"] - elapsed_seconds
            if "max_elapsed_seconds" in limits else float("inf")
        )
        return {
            "limits": limits,
            "calls": int(prior.get("calls", 0)),
            "input_tokens": int(prior.get("input_tokens", 0)),
            "output_tokens": int(prior.get("output_tokens", 0)),
            "deadline": deadline,
        }

    @staticmethod
    def _clamp_limits(base_limits: dict[str, int], extra_limits: dict[str, Any] | None) -> dict[str, int]:
        allowed_keys = {"max_calls", "max_input_tokens", "max_output_tokens", "max_elapsed_seconds"}
        merged = dict(base_limits)
        if extra_limits is None:
            return merged
        if not isinstance(extra_limits, dict) or extra_limits.keys() - allowed_keys:
            raise WorkflowRejected("council_limits contains unsupported fields")
        for key, value in extra_limits.items():
            if not isinstance(value, int) or isinstance(value, bool) or value < 1:
                raise WorkflowRejected("council_limits values must be positive integers")
            merged[key] = min(merged[key], value) if key in merged else value
        return merged

    def _validate_steps_common(self, parent: dict[str, Any], steps: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
        if not steps or len(steps) > 12:
            raise WorkflowRejected("workflow must contain between 1 and 12 bounded role steps")
        decision = authorize_operation(parent, "delegate_role", self.runtime.broker.workspace)
        if not decision["allowed"]:
            raise WorkflowRejected("parent capsule does not authorize role delegation")
        task_ids: set[str] = set()
        covered_criteria: set[str] = set()
        parent_paths = parent["allowed_paths"]
        parent_criteria = {item["criterion_id"] for item in parent["acceptance_criteria"]}
        prepared_steps: list[dict[str, Any]] = []
        for index, step in enumerate(steps):
            try:
                prepared = self.runtime._prepare_task(step)
            except CapsuleRejected as exc:
                raise WorkflowRejected(f"step {index} is invalid: {exc}") from exc
            if prepared["task_id"] in task_ids:
                raise WorkflowRejected("workflow step task IDs must be unique")
            task_ids.add(prepared["task_id"])
            if prepared["risk_tier"] not in RISK_RANK or RISK_RANK[prepared["risk_tier"]] < RISK_RANK[parent["risk_tier"]]:
                raise WorkflowRejected("a workflow step cannot lower the parent risk tier")
            if DATA_RANK[prepared["data_classification"]] < DATA_RANK[parent["data_classification"]]:
                raise WorkflowRejected("a workflow step cannot lower the parent data classification")
            if not set(prepared["allowed_operations"]).issubset(parent["allowed_operations"]):
                raise WorkflowRejected("a workflow step cannot expand the parent operation scope")
            if not set(prepared.get("allowed_check_ids", [])).issubset(parent.get("allowed_check_ids", [])):
                raise WorkflowRejected("a workflow step cannot expand the parent check allowlist")
            for raw_path in prepared["allowed_paths"]:
                try:
                    within_parent = any(path_is_within_scope(self.runtime.broker.workspace, raw_path, scope)
                                        for scope in parent_paths)
                except (OSError, ValueError, RuntimeError, TypeError) as exc:
                    raise WorkflowRejected("workflow path is invalid or escapes the workspace") from exc
                if not within_parent:
                    raise WorkflowRejected("a workflow step cannot expand the parent path scope")
            step_criteria = {item["criterion_id"] for item in prepared["acceptance_criteria"]}
            if not step_criteria.issubset(parent_criteria):
                raise WorkflowRejected("a workflow step cannot add parent acceptance criteria")
            covered_criteria.update(step_criteria)
            prepared_steps.append(prepared)
        if covered_criteria != parent_criteria:
            raise WorkflowRejected("workflow steps must collectively cover every parent acceptance criterion")
        return prepared_steps

    def _validated_step_backends(
            self, steps: Sequence[dict[str, Any]],
            backend: ModelBackend | Mapping[str, ModelBackend]) -> list[ModelBackend]:
        prepared = [self.runtime._prepare_task(step) for step in steps]
        selected = [self.runtime._select_backend(task, backend) for task in prepared]
        builders = [selected[i] for i, task in enumerate(prepared)
                    if task["assignment_role"] == "Vishnu"]
        for i, task in enumerate(prepared):
            if task["assignment_role"] != "Shiva" or task["risk_tier"] != "critical" or not builders:
                continue
            verifier = selected[i]
            verifier_identity = (getattr(verifier, "provider_id", None), getattr(verifier, "model_id", None))
            if any(verifier_identity == (getattr(builder, "provider_id", None), getattr(builder, "model_id", None))
                   for builder in builders):
                raise WorkflowRejected(
                    "critical Shiva verification must use a different provider/model identity from Vishnu")
        return selected

    def validate_plan(self, parent: dict[str, Any], steps: Sequence[dict[str, Any]]) -> None:
        parent = self.runtime._prepare_task(parent)
        self._validate_steps_common(parent, steps)
        required_tiers = {parent["risk_tier"], *(step["risk_tier"] for step in steps)}
        for tier in required_tiers:
            active_roles = {
                step["assignment_role"] for step in steps
                if RISK_RANK[step["risk_tier"]] >= RISK_RANK[tier]
            }
            tier_roles = {
                role
                for configured_tier, roles in self.runtime.project_profile["required_roles_by_risk"].items()
                if RISK_RANK[configured_tier] <= RISK_RANK[tier]
                for role in roles
            }
            if not tier_roles.issubset(active_roles):
                raise WorkflowRejected(f"workflow steps do not execute every role required for {tier} risk")

    def validate_council(
        self,
        parent: dict[str, Any],
        steps: Sequence[dict[str, Any]],
        *,
        material_tradeoff: bool = False,
        council_limits: dict[str, int] | None = None,
    ) -> tuple[list[dict[str, Any]], dict[str, int]]:
        parent = self.runtime._prepare_task(parent)
        if parent["risk_tier"] == "routine" and not material_tradeoff:
            raise WorkflowRejected("design council is restricted to elevated/critical tasks or material_tradeoff=True")
        if len(steps) > MAX_COUNCIL_STEPS:
            raise WorkflowRejected(f"design council supports at most {MAX_COUNCIL_STEPS} bounded role steps")
        prepared_steps = self._validate_steps_common(parent, steps)
        distinct_roles = {step["assignment_role"] for step in prepared_steps}
        if len(prepared_steps) < 2 or len(distinct_roles) < 2:
            raise WorkflowRejected("design council requires at least two distinct specialist roles")
        for step in prepared_steps:
            if "write_assigned_paths" in step["allowed_operations"]:
                raise WorkflowRejected("council steps must be read-only and cannot allow write_assigned_paths")
        effective_limits = self._clamp_limits(parent.get("execution_limits", {}), council_limits)
        if not any(key in effective_limits for key in ("max_calls", "max_input_tokens", "max_output_tokens")):
            raise WorkflowRejected("design council requires an explicit call or token execution limit")
        return prepared_steps, effective_limits

    @staticmethod
    def _extract_council_consensus(
        outcome: RunOutcome,
        role: str,
        *,
        round_num: int,
    ) -> tuple[bool, list[str]]:
        if outcome.status != "complete" or outcome.result is None:
            detail = (outcome.result.get("findings") if outcome.result else None) or outcome.errors or [outcome.status]
            return False, [f"{role} (R{round_num}): {'; '.join(detail)}"]
        pos = outcome.result.get("council_position")
        if not isinstance(pos, dict):
            return False, [f"{role} (R{round_num}): missing explicit council_position"]
        agreement = pos.get("agreement_status")
        objections = list(pos.get("unresolved_objections") or ())
        if round_num == 1:
            if agreement == "disagree" or objections:
                reasons = objections or [pos.get("rationale", "disagreed in round 1")]
                return False, [f"{role} (R1): {'; '.join(reasons)}"]
            return True, []
        if agreement != "agree" or objections:
            reasons = objections or [pos.get("rationale") or f"agreement_status={agreement}"]
            return False, [f"{role} (R2): {'; '.join(reasons)}"]
        return True, []

    @staticmethod
    def _consensus_digest(
        parent_digest: str,
        round1: Sequence[RunOutcome],
        round2: Sequence[RunOutcome],
        usage_totals: dict[str, int] | None = None,
    ) -> str:
        return digest_json({
            "parent_task_digest": parent_digest,
            "usage_totals": usage_totals or {},
            "round1_runs": [
                {
                    "run_id": item.run_id,
                    "task_id": item.result.get("task_id") if item.result else None,
                    "agent": item.result.get("agent") if item.result else None,
                    "result_hash": digest_json(item.result) if item.result is not None else None,
                }
                for item in round1
            ],
            "round2_runs": [
                {
                    "run_id": item.run_id,
                    "task_id": item.result.get("task_id") if item.result else None,
                    "agent": item.result.get("agent") if item.result else None,
                    "result_hash": digest_json(item.result) if item.result is not None else None,
                    "council_position": item.result.get("council_position") if item.result else None,
                }
                for item in round2
            ],
        })

    def _finalize_council_outcome(self, outcome: CouncilOutcome) -> CouncilOutcome:
        outcome.usage_report = self.task_usage_report(outcome)
        return outcome

    def _verify_council_journal_runs(self, outcome: CouncilOutcome) -> None:
        for run_outcome in (*outcome.round1, *outcome.round2):
            if run_outcome.status != "complete" or run_outcome.result is None:
                raise ApprovalDenied("council run did not complete with a structured result")
            task_id = run_outcome.result.get("task_id")
            role = run_outcome.result.get("agent")
            if not isinstance(task_id, str) or not isinstance(role, str):
                raise ApprovalDenied("council result is missing task_id or agent identity")
            result_hash = digest_json(run_outcome.result)
            if not self.runtime.store.verify_completed_run(run_outcome.run_id, task_id, role, result_hash):
                raise ApprovalDenied("council run task, role, or result digest does not match the runtime journal")

    @staticmethod
    def _default_council_5w2h(
        parent: dict[str, Any],
        steps: Sequence[dict[str, Any]],
        disagreements: Sequence[str],
        outcomes: Sequence[RunOutcome],
    ) -> dict[str, Any]:
        roles = ", ".join(dict.fromkeys(step["assignment_role"] for step in steps))
        positions = list(disagreements) or ["Material architecture decision approval required by project profile"]
        options: list[str] = []
        evidence_refs: list[str] = []
        tradeoffs: list[str] = []
        unresolved_risks: list[str] = []
        for outcome in outcomes:
            if not outcome.result:
                continue
            pos = outcome.result.get("council_position")
            if isinstance(pos, dict):
                opt = pos.get("proposed_option")
                rat = pos.get("rationale")
                if isinstance(opt, str) and opt.strip():
                    entry = f"{outcome.result['agent']}: {opt.strip()}"
                    if entry not in options:
                        options.append(entry)
                if isinstance(rat, str) and rat.strip():
                    t_entry = f"{outcome.result['agent']}: {rat.strip()}"
                    if t_entry not in tradeoffs:
                        tradeoffs.append(t_entry)
            for risk in outcome.result.get("risks", ()):
                if isinstance(risk, str) and risk.strip() and risk.strip() not in unresolved_risks:
                    unresolved_risks.append(risk.strip())
            for ev in outcome.result.get("evidence", ()):
                if isinstance(ev, dict) and ev.get("verification") != "unverified" and isinstance(ev.get("evidence_id"), str):
                    ref = f"{outcome.result['task_id']}:{ev['evidence_id']}"
                    if ref not in evidence_refs:
                        evidence_refs.append(ref)
        for item in disagreements:
            if item not in unresolved_risks:
                unresolved_risks.append(item)
        if not options:
            options = [f"Authorize one direction for {parent['task_id']} or keep work blocked"]
        if not evidence_refs:
            evidence_refs = [f"council-run:{outcome.run_id}" for outcome in outcomes] or [f"task:{parent['task_id']}"]
        return build_5w2h_brief(
            who=["Human owner (approver)", f"Brahma (orchestrator) & council: {roles}"],
            what=positions,
            when=f"Pre-implementation gate for {parent['task_id']} ({parent['risk_tier']} risk)",
            where=list(parent["allowed_paths"]),
            why=parent["objective"],
            how="Review specialist options, tradeoffs, and objections, approve one direction, and authorize implementation.",
            decision_requested=f"Select and approve the direction for {parent['task_id']} before implementation.",
            options=options,
            evidence_refs=evidence_refs,
            how_much=f"{len(steps)} council role(s); {len(disagreements)} unresolved objection(s); {len(outcomes)} council turn(s)",
            tradeoffs=tradeoffs or None,
            unresolved_risks=unresolved_risks or None,
        )

    def _record_council_alignment(self, parent: dict[str, Any], consensus_digest: str) -> str:
        council_run_id = self.runtime.store.start_run(f"{parent['task_id']}:council-aligned", consensus_digest)
        try:
            self.runtime.store.record_event(
                council_run_id, "council_aligned", "Brahma", action_id="council-consensus",
                resource_id=parent["task_id"], status="aligned", payload_hash=consensus_digest,
            )
            self.runtime.store.finish_run(council_run_id, "complete")
        except BaseException:
            self.runtime.store.finish_run(council_run_id, "interrupted")
            raise
        return council_run_id

    def _request_council_gate_approval(
        self,
        parent: dict[str, Any],
        brief: dict[str, Any],
        consensus_digest: str,
        *,
        force: bool,
    ) -> tuple[bool, str]:
        brief_digest = digest_json(brief)
        council_run_id = self.runtime.store.start_run(f"{parent['task_id']}:council-gate", brief_digest)
        try:
            approved = self.runtime.broker.request_category_approval(
                "material_architecture_decision", parent, council_run_id, "Brahma",
                "council-human-gate", parent["task_id"], brief, force=force,
            )
            if approved:
                self.runtime.store.record_event(
                    council_run_id, "approval", "Brahma", action_id="council-human-gate",
                    resource_id=parent["task_id"], status="approved", payload_hash=brief_digest,
                )
                self.runtime.store.record_event(
                    council_run_id, "council_aligned", "Brahma", action_id="council-consensus",
                    resource_id=parent["task_id"], status="aligned", payload_hash=consensus_digest,
                )
            self.runtime.store.finish_run(council_run_id, "complete" if approved else "blocked")
        except BaseException:
            self.runtime.store.finish_run(council_run_id, "interrupted")
            raise
        return approved, council_run_id

    def run_council(
        self,
        parent: dict[str, Any],
        steps: Sequence[dict[str, Any]],
        backend: ModelBackend | Mapping[str, ModelBackend],
        *,
        material_tradeoff: bool = False,
        council_limits: dict[str, int] | None = None,
        brief_5w2h: dict[str, Any] | None = None,
    ) -> CouncilOutcome:
        """Run 2 read-only alignment rounds; resolve in R2 or escalate via a bound 5W2H gate."""
        prepared_steps, effective_limits = self.validate_council(
            parent, steps, material_tradeoff=material_tradeoff, council_limits=council_limits,
        )
        parent = self.runtime._prepare_task(parent)
        parent_digest = digest_json(parent)
        if brief_5w2h is not None:
            brief_errors = validate_5w2h_brief(brief_5w2h)
            if brief_errors:
                raise CapsuleRejected("; ".join(brief_errors))
        selected_backends = self._validated_step_backends(prepared_steps, backend)
        workflow_budget = self._new_budget(effective_limits)
        council_started = time.monotonic()
        active_roles = {step["assignment_role"] for step in prepared_steps}

        def snapshot_totals() -> dict[str, int]:
            return {
                "calls": workflow_budget["calls"],
                "input_tokens": workflow_budget["input_tokens"],
                "output_tokens": workflow_budget["output_tokens"],
                "elapsed_ms": max(0, int((time.monotonic() - council_started) * 1000)),
            }

        round1: list[RunOutcome] = []
        round1_summaries: list[dict[str, Any]] = []
        for index, prepared_step in enumerate(prepared_steps):
            if self._budget_exhausted(effective_limits, workflow_budget):
                brief = brief_5w2h or self._default_council_5w2h(parent, prepared_steps, ["Council budget reached in R1"], round1)
                return self._finalize_council_outcome(CouncilOutcome(
                    "turn_limit", round1, [], ["Council budget reached"], True, None, brief,
                    parent_digest, digest_json(brief), usage_totals=snapshot_totals(),
                ))
            outcome = self.runtime._run_prepared(
                prepared_step, selected_backends[index], (), None, workflow_budget, active_roles,
            )
            round1.append(outcome)
            ok, reasons = self._extract_council_consensus(outcome, prepared_step["assignment_role"], round_num=1)
            if outcome.status != "complete" or outcome.result is None:
                brief = brief_5w2h or self._default_council_5w2h(parent, prepared_steps, reasons, round1)
                return self._finalize_council_outcome(CouncilOutcome(
                    outcome.status, round1, [], reasons, True, None, brief,
                    parent_digest, digest_json(brief), usage_totals=snapshot_totals(),
                ))
            round1_summaries.append({
                "round": 1,
                "task_id": outcome.result["task_id"],
                "agent": outcome.result["agent"],
                "status": outcome.result["status"],
                "findings": list(outcome.result["findings"]),
                "risks": list(outcome.result["risks"]),
                "council_position": copy.deepcopy(outcome.result.get("council_position")),
                "round1_had_objection": not ok,
            })

        # Escalation is determined from Round 2 final positions so Round 2 can resolve Round 1 dissent.
        round2: list[RunOutcome] = []
        disagreements: list[str] = []
        for index, prepared_step in enumerate(prepared_steps):
            if self._budget_exhausted(effective_limits, workflow_budget):
                brief = brief_5w2h or self._default_council_5w2h(parent, prepared_steps, ["Council budget reached in R2"], round1 + round2)
                return self._finalize_council_outcome(CouncilOutcome(
                    "turn_limit", round1, round2, disagreements, True, None, brief,
                    parent_digest, digest_json(brief), usage_totals=snapshot_totals(),
                ))
            peer_briefs = [item for peer_index, item in enumerate(round1_summaries) if peer_index != index]
            outcome = self.runtime._run_prepared(
                prepared_step, selected_backends[index], peer_briefs, None, workflow_budget, active_roles,
            )
            round2.append(outcome)
            if outcome.status in {"failed", "turn_limit"}:
                reasons = [f"{prepared_step['assignment_role']} (R2): {', '.join(outcome.errors) or outcome.status}"]
                brief = brief_5w2h or self._default_council_5w2h(parent, prepared_steps, reasons, round1 + round2)
                return self._finalize_council_outcome(CouncilOutcome(
                    outcome.status, round1, round2, reasons, True, None, brief,
                    parent_digest, digest_json(brief), usage_totals=snapshot_totals(),
                ))
            _, reasons = self._extract_council_consensus(outcome, prepared_step["assignment_role"], round_num=2)
            disagreements.extend(reasons)

        usage_totals = snapshot_totals()
        consensus_digest = self._consensus_digest(parent_digest, round1, round2, usage_totals)
        gate_configured = "material_architecture_decision" in self.runtime.project_profile["approval_required"]
        requires_gate = bool(disagreements) or gate_configured
        if not requires_gate:
            council_run_id = self._record_council_alignment(parent, consensus_digest)
            return self._finalize_council_outcome(CouncilOutcome(
                "aligned", round1, round2, [], False, None, None,
                parent_digest, None, None, council_run_id, consensus_digest, usage_totals,
            ))

        brief = (
            copy.deepcopy(brief_5w2h) if brief_5w2h is not None
            else self._default_council_5w2h(parent, prepared_steps, disagreements, round1 + round2)
        )
        brief_digest = digest_json(brief)
        if self.runtime.broker.approval_service is not None:
            approved, council_run_id = self._request_council_gate_approval(
                parent, brief, consensus_digest, force=bool(disagreements),
            )
            return self._finalize_council_outcome(CouncilOutcome(
                "aligned" if approved else "blocked",
                round1, round2, disagreements, True, approved, brief,
                parent_digest, brief_digest, council_run_id,
                council_run_id if approved else None,
                consensus_digest if approved else None,
                usage_totals,
            ))
        return self._finalize_council_outcome(CouncilOutcome(
            "needs_human_gate", round1, round2, disagreements, True, None, brief,
            parent_digest, brief_digest, None, None, consensus_digest, usage_totals,
        ))

    def _validate_council_for_run(self, prepared_parent: dict[str, Any], council_outcome: CouncilOutcome | None,
                                  *, require_council: bool) -> None:
        gate_required = (
            "material_architecture_decision" in self.runtime.project_profile["approval_required"]
            and prepared_parent["risk_tier"] in {"elevated", "critical"}
        )
        if council_outcome is None:
            if require_council or gate_required:
                raise ApprovalDenied("elevated/critical workflow requires an aligned Design Council outcome before execution")
            return
        if not isinstance(council_outcome, CouncilOutcome):
            raise WorkflowRejected("council_outcome must be a CouncilOutcome instance")
        expected_parent_digest = digest_json(prepared_parent)
        if council_outcome.parent_task_digest != expected_parent_digest:
            raise WorkflowRejected("council_outcome does not match the parent task capsule")
        if council_outcome.status != "aligned":
            raise ApprovalDenied(f"council outcome status {council_outcome.status!r} does not authorize execution")
        if len(council_outcome.round1) < 2 or len(council_outcome.round2) != len(council_outcome.round1):
            raise ApprovalDenied("council outcome must include completed round 1 and round 2 results from at least two roles")
        r2_roles = {item.result.get("agent") for item in council_outcome.round2 if item.result}
        if len(r2_roles) < 2:
            raise ApprovalDenied("council outcome must reflect consensus from at least two distinct roles")
        if len(set(council_outcome.run_ids)) != len(council_outcome.run_ids):
            raise ApprovalDenied("council outcome contains duplicate run identifiers")
        self._verify_council_journal_runs(council_outcome)
        for outcome in council_outcome.round2:
            role = outcome.result.get("agent", "unknown") if outcome.result else "unknown"
            ok, reasons = self._extract_council_consensus(outcome, role, round_num=2)
            if not ok and not council_outcome.needs_human_gate:
                raise ApprovalDenied("council round 2 does not establish explicit consensus: " + "; ".join(reasons))
        expected_consensus = self._consensus_digest(
            expected_parent_digest, council_outcome.round1, council_outcome.round2, council_outcome.usage_totals,
        )
        if (not council_outcome.council_run_id
                or council_outcome.consensus_digest != expected_consensus
                or not self.runtime.store.has_event(council_outcome.council_run_id, "council_aligned", "aligned", expected_consensus)):
            raise ApprovalDenied("council alignment record is missing or tampered in the runtime journal")
        if council_outcome.needs_human_gate:
            if council_outcome.human_approved is not True or council_outcome.brief_5w2h is None:
                raise ApprovalDenied("council human gate has not been approved")
            if validate_5w2h_brief(council_outcome.brief_5w2h):
                raise ApprovalDenied("council human-gate 5W2H brief is invalid")
            expected_digest = digest_json(council_outcome.brief_5w2h)
            if council_outcome.brief_digest != expected_digest or not council_outcome.approval_run_id:
                raise ApprovalDenied("council approval is not bound to the 5W2H brief digest")
            if not self.runtime.store.has_event(council_outcome.approval_run_id, "approval", "approved", expected_digest):
                raise ApprovalDenied("council approval record is missing from the runtime journal")

    def approve_council(self, parent: dict[str, Any], council_outcome: CouncilOutcome) -> CouncilOutcome:
        """Record a trusted human approval bound to an existing council 5W2H brief."""
        parent = self.runtime._prepare_task(parent)
        if not isinstance(council_outcome, CouncilOutcome):
            raise WorkflowRejected("council_outcome must be a CouncilOutcome instance")
        parent_digest = digest_json(parent)
        if council_outcome.parent_task_digest != parent_digest:
            raise WorkflowRejected("council_outcome does not match the parent task capsule")
        if len(council_outcome.round1) < 2 or len(council_outcome.round2) != len(council_outcome.round1):
            raise ApprovalDenied("cannot approve an incomplete council outcome")
        self._verify_council_journal_runs(council_outcome)
        if council_outcome.brief_5w2h is None or validate_5w2h_brief(council_outcome.brief_5w2h):
            raise ApprovalDenied("a valid 5W2H brief is required before recording approval")
        consensus_digest = self._consensus_digest(
            parent_digest, council_outcome.round1, council_outcome.round2, council_outcome.usage_totals,
        )
        approved, council_run_id = self._request_council_gate_approval(
            parent, council_outcome.brief_5w2h, consensus_digest, force=True,
        )
        return self._finalize_council_outcome(CouncilOutcome(
            "aligned" if approved else "blocked",
            council_outcome.round1,
            council_outcome.round2,
            council_outcome.disagreements,
            True,
            approved,
            copy.deepcopy(council_outcome.brief_5w2h),
            parent_digest,
            digest_json(council_outcome.brief_5w2h),
            council_run_id,
            council_run_id if approved else None,
            consensus_digest if approved else None,
            copy.deepcopy(council_outcome.usage_totals),
        ))

    def task_usage_report(
        self,
        council_outcome: CouncilOutcome | None,
        workflow_outcome: WorkflowOutcome | None = None,
        *,
        include_actions: bool = False,
    ) -> dict[str, Any]:
        """Aggregate council rounds and implementation runs into one task-level usage report."""
        response_ids: list[str] = []
        if council_outcome is not None:
            response_ids.extend(council_outcome.run_ids)
        if workflow_outcome is not None:
            response_ids.extend(workflow_outcome.run_ids)
        return usage_meter.report_for_responses(
            self.runtime.broker.project_id, response_ids, self.runtime.broker.usage_db,
            include_actions=include_actions,
        )

    def run_with_council(
        self,
        parent: dict[str, Any],
        council_steps: Sequence[dict[str, Any]],
        workflow_steps: Sequence[dict[str, Any]],
        backend: ModelBackend | Mapping[str, ModelBackend],
        *,
        material_tradeoff: bool = False,
        council_limits: dict[str, int] | None = None,
        brief_5w2h: dict[str, Any] | None = None,
    ) -> tuple[CouncilOutcome, WorkflowOutcome | None]:
        """Run the 2-round Design Council and gate implementation on alignment/approval."""
        self.validate_plan(parent, workflow_steps)
        council_outcome = self.run_council(
            parent, council_steps, backend,
            material_tradeoff=material_tradeoff,
            council_limits=council_limits,
            brief_5w2h=brief_5w2h,
        )
        if council_outcome.status != "aligned":
            return council_outcome, None
        workflow_outcome = self.run(
            parent, workflow_steps, backend,
            council_outcome=council_outcome, require_council=True,
        )
        return council_outcome, workflow_outcome

    def run(
        self,
        parent: dict[str, Any],
        steps: Sequence[dict[str, Any]],
        backend: ModelBackend | Mapping[str, ModelBackend],
        *,
        council_outcome: CouncilOutcome | None = None,
        require_council: bool = False,
    ) -> WorkflowOutcome:
        self.validate_plan(parent, steps)
        parent = self.runtime._prepare_task(parent)
        self._validate_council_for_run(parent, council_outcome, require_council=require_council)
        selected_backends = self._validated_step_backends(steps, backend)
        parent_limits = parent.get("execution_limits", {})
        workflow_budget = self._new_budget(parent_limits, council_outcome.usage_totals if council_outcome is not None else None)
        outcomes: list[RunOutcome] = []
        prior_results: list[tuple[str, dict[str, Any]]] = []
        active_roles = {step["assignment_role"] for step in steps}
        for step_index, step in enumerate(steps):
            if self._budget_exhausted(parent_limits, workflow_budget):
                partial = WorkflowOutcome("turn_limit", outcomes)
                partial.usage_report = self.task_usage_report(council_outcome, partial)
                return partial
            prepared_step = self.runtime._prepare_task(step)
            selected_backend = selected_backends[step_index]
            is_isolated_reviewer = (
                prepared_step["assignment_role"] in {"Shiva", "Parvati"}
                and prepared_step["risk_tier"] in {"elevated", "critical"}
            )
            visible_results = [] if is_isolated_reviewer else [result for _, result in prior_results]
            outcome = self.runtime._run_prepared(prepared_step, selected_backend, visible_results, None,
                                                 workflow_budget, active_roles)
            outcomes.append(outcome)
            if outcome.status != "complete" or outcome.result is None:
                partial = WorkflowOutcome(outcome.status, outcomes)
                partial.usage_report = self.task_usage_report(council_outcome, partial)
                return partial
            prior_results.append((prepared_step["assignment_role"], outcome.result))
        finished = WorkflowOutcome("complete", outcomes)
        finished.usage_report = self.task_usage_report(council_outcome, finished)
        return finished
