import sys
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agent_runtime import (  # noqa: E402
    AgentRuntime, ApprovalDenied, CapsuleRejected, ModelReply, PolicyDenied, PreparedModelRequest, RuntimeStore, canonical_json,
    ToolBroker, ToolRegistry, ToolSpec, WorkflowOrchestrator, WorkflowRejected, build_5w2h_brief, digest_json,
    prepare_task_for_profile, validate_5w2h_brief,
)


class Backend:
    provider_id = "offline-test"
    model_id = "deterministic-fixture"

    def __init__(self, replies):
        self.replies = iter(replies)
        self.requests = []

    def prepare_request(self, role, capsule, history, tools, request_id, limits):
        payload = {"role": role, "capsule": capsule, "history": history, "tools": tools, "limits": limits}
        return PreparedModelRequest(request_id, self.provider_id, self.model_id,
                                    json.dumps(payload, sort_keys=True, separators=(",", ":")))

    def invoke(self, request):
        self.requests.append(request)
        return next(self.replies)


class Approval:
    def __init__(self, answer):
        self.answer = answer
        self.requests = []

    def approve(self, request):
        self.requests.append(request)
        return self.answer


class AgentRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "src").mkdir()
        self.task = {
            "task_id": "task-1", "objective": "inspect assigned source", "risk_tier": "routine",
            "data_classification": "internal", "assignment_role": "Vishnu", "model_profile": "coding",
            "allowed_paths": ["src"], "allowed_operations": ["inspect", "run_checks"],
            "allowed_check_ids": ["unit-tests"], "acceptance_criteria": [
                {"criterion_id": "AC-1", "description": "return a valid report"}],
            "dependencies": [], "constraints": [], "repository_context": [],
        }
        self.store = RuntimeStore(self.root / "runtime.sqlite3")
        self.usage_db = self.root / "usage.sqlite3"
        self.profile = {
            "profile_version": 2, "project_id": "test-project", "risk_tier": "routine",
            "data_classification": "internal", "approval_required": [],
            "optional_task_limits": {"max_calls": None, "max_input_tokens": None,
                                     "max_output_tokens": None, "max_elapsed_seconds": None},
            "cost_reporting": "on_demand",
            "required_roles_by_risk": {"routine": ["Vishnu"], "elevated": ["Vishnu"], "critical": ["Vishnu"]},
        }

    def registry(self, handler=None, approval=False):
        registry = ToolRegistry()
        registry.register(ToolSpec(
            "read_source", "Read a file under assigned source", "inspect",
            handler or (lambda args, action_id: {"path": args["path"], "text": "fixture"}),
            {"path": "string"}, frozenset({"path"}), path_argument="path",
            allowed_roles=frozenset({"Vishnu"}), requires_approval=approval,
        ))
        return registry

    def broker_run(self, broker, task):
        prepared = prepare_task_for_profile(task, broker.project_profile)
        task_hash = digest_json(prepared)
        run_id = self.store.start_run(prepared["task_id"], task_hash)
        broker._register_run(run_id, prepared["task_id"], task_hash, {prepared["assignment_role"]})
        return run_id

    def test_complete_run_routes_tool_through_broker_and_validates_result(self):
        result = {"task_id": "task-1", "agent": "Vishnu", "status": "COMPLETE", "findings": [],
                  "evidence": [{"evidence_id": "ev-1", "claim": "fixture validated", "source": "test fixture",
                                "location": "test", "verification": "deterministic_check"}],
                  "criteria": [{"criterion_id": "AC-1", "status": "pass", "evidence_ids": ["ev-1"]}],
                  "assumptions": [], "uncertainty": [], "risks": []}
        backend = Backend([
            ModelReply(kind="tool_call", tool_id="read_source", call_id="call-1", arguments={"path": "src/a.py"}),
            ModelReply(kind="final", result=result),
        ])
        runtime = AgentRuntime(self.root, self.store, self.registry(), self.profile, self.usage_db)
        outcome = runtime.run(self.task, backend)
        self.assertEqual(outcome.status, "complete")
        self.assertEqual(outcome.tool_calls, 1)

    def test_call_id_cannot_replay_with_different_arguments_even_in_memory(self):
        broker = ToolBroker(self.root, self.registry(), self.store, self.profile, self.usage_db)
        run_id = self.broker_run(broker, self.task)
        first = {"tool_id": "read_source", "call_id": "same", "arguments": {"path": "src/a.py"}}
        self.assertEqual(broker.execute(self.task, run_id, first)["path"], "src/a.py")
        changed = {"tool_id": "read_source", "call_id": "same", "arguments": {"path": "src/b.py"}}
        with self.assertRaises(PolicyDenied):
            broker.execute(self.task, run_id, changed)

    def test_broker_rejects_calls_without_active_runtime_context(self):
        broker = ToolBroker(self.root, self.registry(), self.store, self.profile, self.usage_db)
        task_hash = digest_json(prepare_task_for_profile(self.task, self.profile))
        run_id = self.store.start_run("task-1", task_hash)
        with self.assertRaises(PolicyDenied):
            broker.execute(self.task, run_id, {
                "tool_id": "read_source", "call_id": "unbound-run", "arguments": {"path": "src/a.py"},
            })

    def test_approval_is_bound_to_exact_action(self):
        approval = Approval(False)
        broker = ToolBroker(self.root, self.registry(approval=True), self.store, self.profile, self.usage_db, approval)
        run_id = self.broker_run(broker, self.task)
        call = {"tool_id": "read_source", "call_id": "approve-1", "arguments": {"path": "src/a.py"}}
        with self.assertRaises(ApprovalDenied):
            broker.execute(self.task, run_id, call)
        self.assertEqual(approval.requests[0].arguments, {"path": "src/a.py"})
        self.assertEqual(len(approval.requests[0].action_digest), 64)

    def test_truthy_non_boolean_approval_fails_closed(self):
        class InvalidApproval(Approval):
            def approve(self, request):
                return "approved"
        self.task["risk_tier"] = "elevated"
        broker = ToolBroker(self.root, self.registry(), self.store, self.profile, self.usage_db, InvalidApproval(True))
        run_id = self.broker_run(broker, self.task)
        with self.assertRaises(ApprovalDenied):
            broker.execute(self.task, run_id, {
                "tool_id": "read_source", "call_id": "invalid-approval", "arguments": {"path": "src/a.py"},
            })

    def test_workflow_rejects_step_that_expands_parent_scope(self):
        parent = dict(self.task)
        parent["assignment_role"] = "Brahma"
        parent["allowed_operations"] = ["inspect", "delegate_role"]
        parent["allowed_paths"] = ["src"]
        parent["allowed_check_ids"] = []
        step = dict(self.task)
        step["allowed_paths"] = ["."]
        step["allowed_operations"] = ["inspect"]
        step["allowed_check_ids"] = []
        runtime = AgentRuntime(self.root, self.store, ToolRegistry(), self.profile, self.usage_db)
        from agent_runtime import WorkflowRejected
        with self.assertRaises(WorkflowRejected):
            WorkflowOrchestrator(runtime).validate_plan(parent, [step])

    def test_workflow_requires_collective_parent_criteria_coverage(self):
        from agent_runtime import WorkflowRejected
        parent = dict(self.task)
        parent["assignment_role"] = "Brahma"
        parent["allowed_operations"] = ["inspect", "delegate_role"]
        parent["allowed_check_ids"] = []
        parent["acceptance_criteria"] = [
            {"criterion_id": "AC-1", "description": "first"},
            {"criterion_id": "AC-2", "description": "second"},
        ]
        step = dict(self.task)
        step["allowed_operations"] = ["inspect"]
        step["allowed_check_ids"] = []
        step["acceptance_criteria"] = [parent["acceptance_criteria"][0]]
        runtime = AgentRuntime(self.root, self.store, ToolRegistry(), self.profile, self.usage_db)
        with self.assertRaises(WorkflowRejected):
            WorkflowOrchestrator(runtime).validate_plan(parent, [step])

    def test_high_risk_task_requires_trusted_approval_even_if_tool_flag_is_false(self):
        self.task["risk_tier"] = "elevated"
        broker = ToolBroker(self.root, self.registry(), self.store, self.profile, self.usage_db)
        run_id = self.broker_run(broker, self.task)
        with self.assertRaises(ApprovalDenied):
            broker.execute(self.task, run_id, {
                "tool_id": "read_source", "call_id": "risk-1", "arguments": {"path": "src/a.py"},
            })

    def test_backend_cannot_mutate_authorization_capsule(self):
        class MutatingBackend(Backend):
            def prepare_request(self, role, capsule, history, tools, request_id, limits):
                capsule["allowed_paths"] = ["."]
                return PreparedModelRequest(request_id, self.provider_id, self.model_id,
                                            json.dumps({"tampered": True}, separators=(",", ":")))
            def invoke(self, request):
                return ModelReply(kind="tool_call", tool_id="read_source", call_id="mutate-1",
                                  arguments={"path": ".agent-standard"})
        outcome = AgentRuntime(self.root, self.store, self.registry(), self.profile, self.usage_db).run(self.task, MutatingBackend([]))
        self.assertEqual(outcome.status, "blocked")

    def test_approval_mutation_cannot_change_handler_arguments(self):
        class MutatingApproval(Approval):
            def approve(self, request):
                request.arguments["path"] = "src/other.py"
                return True
        approval = MutatingApproval(True)
        self.task["risk_tier"] = "elevated"
        broker = ToolBroker(self.root, self.registry(), self.store, self.profile, self.usage_db, approval)
        run_id = self.broker_run(broker, self.task)
        with self.assertRaises(ApprovalDenied):
            broker.execute(self.task, run_id, {
                "tool_id": "read_source", "call_id": "approval-mutation", "arguments": {"path": "src/a.py"},
            })

    def test_configured_token_limit_rejects_over_limit_response(self):
        self.task["execution_limits"] = {"max_input_tokens": 1}
        result = {"task_id": "task-1", "agent": "Vishnu", "status": "COMPLETE", "findings": [],
                  "evidence": [{"evidence_id": "ev-1", "claim": "fixture", "source": "test", "location": "test",
                                "verification": "deterministic_check"}],
                  "criteria": [{"criterion_id": "AC-1", "status": "pass", "evidence_ids": ["ev-1"]}],
                  "assumptions": [], "uncertainty": [], "risks": []}
        backend = Backend([ModelReply(kind="final", result=result,
                                      usage={"input_tokens": 2, "cached_input_tokens": 0, "output_tokens": 1})])
        outcome = AgentRuntime(self.root, self.store, self.registry(), self.profile, self.usage_db).run(self.task, backend)
        self.assertEqual(outcome.status, "turn_limit")

    def test_oversized_model_result_is_rejected_before_contract_acceptance(self):
        result = {"task_id": "task-1", "agent": "Vishnu", "status": "BLOCKED", "findings": ["x" * 600_000],
                  "evidence": [], "criteria": [{"criterion_id": "AC-1", "status": "not_checked", "evidence_ids": []}],
                  "assumptions": [], "uncertainty": [], "risks": []}
        outcome = AgentRuntime(self.root, self.store, self.registry(), self.profile, self.usage_db).run(
            self.task, Backend([ModelReply(kind="final", result=result)]))
        self.assertEqual(outcome.status, "blocked")
        self.assertIn("size limit", outcome.errors[0])

    def test_denied_tool_attempt_is_metered(self):
        usage_db = self.root / "usage.sqlite3"
        broker = ToolBroker(self.root, self.registry(), self.store, self.profile, usage_db)
        run_id = self.broker_run(broker, self.task)
        with self.assertRaises(PolicyDenied):
            broker.execute(self.task, run_id, {
                "tool_id": "read_source", "call_id": "denied-1", "arguments": {"path": "outside.py"},
            })
        db = sqlite3.connect(usage_db)
        try:
            count = db.execute("SELECT COUNT(*) FROM usage_events WHERE action_id='denied-1'").fetchone()[0]
        finally:
            db.close()
        self.assertEqual(count, 1)

    def test_project_baseline_rejects_lower_risk_or_data_classification(self):
        low_risk = dict(self.task, risk_tier="routine")
        self.profile["risk_tier"] = "elevated"
        runtime = AgentRuntime(self.root, self.store, self.registry(), self.profile, self.usage_db)
        with self.assertRaises(CapsuleRejected):
            runtime.run(low_risk, Backend([]))

    def test_direct_run_cannot_skip_lower_tier_required_role(self):
        from agent_runtime import WorkflowRejected
        self.profile["required_roles_by_risk"]["routine"] = ["Vishnu"]
        self.profile["required_roles_by_risk"]["elevated"] = ["Shiva"]
        elevated_task = dict(self.task, risk_tier="elevated", assignment_role="Shiva")
        runtime = AgentRuntime(self.root, self.store, self.registry(), self.profile, self.usage_db)
        with self.assertRaises(WorkflowRejected):
            runtime.run(elevated_task, Backend([]))

    def test_direct_broker_call_cannot_downgrade_project_baseline(self):
        elevated_profile = dict(self.profile, risk_tier="elevated")
        run_id = self.store.start_run("task-1", "hash")
        broker = ToolBroker(self.root, self.registry(), self.store, elevated_profile, self.usage_db)
        with self.assertRaises(PolicyDenied):
            broker.execute(self.task, run_id, {
                "tool_id": "read_source", "call_id": "direct-baseline-bypass", "arguments": {"path": "src/a.py"},
            })

    def test_project_profile_limits_apply_when_task_has_no_tighter_limit(self):
        self.profile["optional_task_limits"]["max_calls"] = 1
        backend = Backend([
            ModelReply(kind="tool_call", tool_id="read_source", call_id="profile-limit-call",
                       arguments={"path": "src/a.py"}),
            ModelReply(kind="tool_call", tool_id="read_source", call_id="profile-limit-call-2",
                       arguments={"path": "src/a.py"}),
        ])
        outcome = AgentRuntime(self.root, self.store, self.registry(), self.profile, self.usage_db).run(self.task, backend)
        self.assertEqual(outcome.status, "turn_limit")
        self.assertEqual(outcome.model_turns, 1)

    def test_model_profile_selects_configured_backend(self):
        result = {"task_id": "task-1", "agent": "Vishnu", "status": "BLOCKED", "findings": [],
                  "evidence": [], "criteria": [{"criterion_id": "AC-1", "status": "not_checked", "evidence_ids": []}],
                  "assumptions": [], "uncertainty": [], "risks": []}
        selected = Backend([ModelReply(kind="final", result=result)])
        unused = Backend([])
        runtime = AgentRuntime(self.root, self.store, ToolRegistry(), self.profile, self.usage_db)
        outcome = runtime.run(self.task, {"coding": selected, "role_default": unused})
        self.assertEqual(outcome.status, "blocked")
        self.assertEqual(len(selected.requests), 1)
        self.assertEqual(unused.requests, [])

    def test_high_risk_review_roles_use_specialized_profile_defaults(self):
        independent = Backend([])
        security = Backend([])
        generic = Backend([])
        verifier = AgentRuntime._select_backend(
            dict(self.task, assignment_role="Shiva", risk_tier="critical", model_profile=None),
            {"independent_verification": independent, "role_default": generic})
        assessor = AgentRuntime._select_backend(
            dict(self.task, assignment_role="Parvati", risk_tier="elevated", model_profile=None),
            {"security_review": security, "role_default": generic})
        self.assertIs(verifier, independent)
        self.assertIs(assessor, security)

    def test_partial_provider_usage_is_not_a_meter_write_error(self):
        result = {"task_id": "task-1", "agent": "Vishnu", "status": "BLOCKED", "findings": [],
                  "evidence": [], "criteria": [{"criterion_id": "AC-1", "status": "not_checked", "evidence_ids": []}],
                  "assumptions": [], "uncertainty": [], "risks": []}
        backend = Backend([ModelReply(kind="final", result=result,
                                      usage={"input_tokens": 11, "output_tokens": 3})])
        runtime = AgentRuntime(self.root, self.store, ToolRegistry(), self.profile, self.usage_db)
        outcome = runtime.run(self.task, backend)
        self.assertEqual(outcome.usage_capture_errors, 0)
        db = sqlite3.connect(self.usage_db)
        try:
            event = db.execute("SELECT usage_status,input_tokens,cached_input_tokens,output_tokens FROM usage_events").fetchone()
        finally:
            db.close()
        self.assertEqual(event, ("partial", 11, None, 3))

    def test_failed_model_request_is_counted_and_recorded_as_unavailable(self):
        class FailingBackend(Backend):
            def invoke(self, request):
                self.requests.append(request)
                raise TimeoutError("synthetic provider timeout")
        backend = FailingBackend([])
        runtime = AgentRuntime(self.root, self.store, ToolRegistry(), self.profile, self.usage_db)
        outcome = runtime.run(self.task, backend)
        self.assertEqual(outcome.status, "failed")
        self.assertEqual(outcome.model_turns, 1)
        self.assertEqual(outcome.usage_capture_errors, 0)
        db = sqlite3.connect(self.usage_db)
        try:
            event = db.execute("SELECT usage_status FROM usage_events WHERE action_type='model'").fetchone()
        finally:
            db.close()
        self.assertEqual(event, ("unavailable",))

    def test_unbound_tool_attempt_does_not_write_usage_event(self):
        broker = ToolBroker(self.root, self.registry(), self.store, self.profile, self.usage_db)
        with self.assertRaises(PolicyDenied):
            broker.execute(self.task, "unbound-run", {
                "tool_id": "read_source", "call_id": "unbound-attempt", "arguments": {"path": "src/a.py"},
            })
        self.assertFalse(self.usage_db.exists())

    def test_project_profile_requires_disclosure_approval_before_model_call(self):
        self.profile["approval_required"] = ["external_data_disclosure"]
        runtime = AgentRuntime(self.root, self.store, self.registry(), self.profile, self.usage_db)
        outcome = runtime.run(self.task, Backend([]))
        self.assertEqual(outcome.status, "blocked")
        self.assertEqual(outcome.model_turns, 0)

    def test_disclosure_approval_binds_to_exact_payload_sent(self):
        self.profile["approval_required"] = ["external_data_disclosure"]
        approval = Approval(True)
        result = {"task_id": "task-1", "agent": "Vishnu", "status": "BLOCKED", "findings": [],
                  "evidence": [], "criteria": [{"criterion_id": "AC-1", "status": "not_checked", "evidence_ids": []}],
                  "assumptions": [], "uncertainty": [], "risks": []}
        backend = Backend([ModelReply(kind="final", result=result)])
        runtime = AgentRuntime(self.root, self.store, self.registry(), self.profile, self.usage_db, approval)
        runtime.run(self.task, backend)
        self.assertEqual(approval.requests[0].arguments["payload_json"], backend.requests[0].payload_json)

    def test_approval_service_failure_blocks_before_provider_call(self):
        class BrokenApproval:
            def approve(self, request):
                raise RuntimeError("approval service offline")
        self.profile["approval_required"] = ["external_data_disclosure"]
        backend = Backend([])
        runtime = AgentRuntime(self.root, self.store, self.registry(), self.profile, self.usage_db, BrokenApproval())
        outcome = runtime.run(self.task, backend)
        self.assertEqual(outcome.status, "blocked")
        self.assertEqual(backend.requests, [])

    def test_project_profile_role_requirements_are_enforced_for_workflow(self):
        from agent_runtime import WorkflowRejected
        self.profile["required_roles_by_risk"]["elevated"] = ["Vishnu", "Parvati"]
        parent = dict(self.task, task_id="parent", assignment_role="Brahma", risk_tier="elevated",
                      allowed_operations=["inspect", "delegate_role"], allowed_check_ids=[])
        step = dict(self.task, task_id="step", risk_tier="elevated", allowed_operations=["inspect"],
                    allowed_check_ids=[])
        runtime = AgentRuntime(self.root, self.store, ToolRegistry(), self.profile, self.usage_db)
        with self.assertRaises(WorkflowRejected):
            WorkflowOrchestrator(runtime).validate_plan(parent, [step])

    def test_workflow_rejects_parent_traversal_scope(self):
        from agent_runtime import WorkflowRejected
        parent = dict(self.task, task_id="parent", assignment_role="Brahma",
                      allowed_paths=["src/"], allowed_operations=["inspect", "delegate_role"],
                      allowed_check_ids=[])
        step = dict(self.task, task_id="escape-step", allowed_paths=["../outside"],
                    allowed_operations=["inspect"], allowed_check_ids=[])
        runtime = AgentRuntime(self.root, self.store, ToolRegistry(), self.profile, self.usage_db)
        with self.assertRaises(WorkflowRejected):
            WorkflowOrchestrator(runtime).validate_plan(parent, [step])

    def test_higher_risk_child_requires_its_own_role_minimum(self):
        from agent_runtime import WorkflowRejected
        self.profile["required_roles_by_risk"]["elevated"] = ["Vishnu", "Parvati"]
        parent = dict(self.task, task_id="parent", assignment_role="Brahma",
                      allowed_operations=["inspect", "delegate_role"], allowed_check_ids=[])
        step = dict(self.task, task_id="elevated-step", risk_tier="elevated",
                    allowed_operations=["inspect"], allowed_check_ids=[])
        runtime = AgentRuntime(self.root, self.store, ToolRegistry(), self.profile, self.usage_db)
        with self.assertRaises(WorkflowRejected):
            WorkflowOrchestrator(runtime).validate_plan(parent, [step])

    def test_parent_orchestrator_label_does_not_satisfy_required_role_coverage(self):
        from agent_runtime import WorkflowRejected
        self.profile["required_roles_by_risk"]["routine"] = ["Brahma", "Vishnu"]
        parent = dict(self.task, task_id="parent", assignment_role="Brahma",
                      allowed_operations=["inspect", "delegate_role"], allowed_check_ids=[])
        step = dict(self.task, task_id="step", allowed_operations=["inspect"], allowed_check_ids=[])
        runtime = AgentRuntime(self.root, self.store, ToolRegistry(), self.profile, self.usage_db)
        with self.assertRaises(WorkflowRejected):
            WorkflowOrchestrator(runtime).validate_plan(parent, [step])

    def test_required_roles_execute_in_a_complete_workflow(self):
        self.profile["required_roles_by_risk"]["routine"] = ["Brahma", "Vishnu"]
        parent = dict(self.task, task_id="parent", assignment_role="Brahma",
                      allowed_operations=["inspect", "delegate_role"], allowed_check_ids=[])
        steps = [
            dict(self.task, task_id="step-vishnu", allowed_operations=["inspect"], allowed_check_ids=[]),
            dict(self.task, task_id="step-brahma", assignment_role="Brahma",
                 allowed_operations=["inspect"], allowed_check_ids=[]),
        ]
        class WorkflowBackend:
            provider_id = "offline-test"
            model_id = "fixture"
            def prepare_request(self, role, capsule, history, tools, request_id, limits):
                return PreparedModelRequest(request_id, self.provider_id, self.model_id,
                                            canonical_json({"task": capsule["task_id"]}))
            def invoke(self, request):
                task_id = json.loads(request.payload_json)["task"]
                return ModelReply(kind="final", provider=request.provider_id, model=request.model_id,
                                  request_id=request.request_id,
                                  result={"task_id": task_id, "agent": "Vishnu" if task_id == "step-vishnu" else "Brahma",
                                          "status": "COMPLETE", "findings": [],
                                          "evidence": [{"evidence_id": "ev", "claim": "fixture", "source": "test",
                                                        "location": "test", "verification": "deterministic_check"}],
                                          "criteria": [{"criterion_id": "AC-1", "status": "pass", "evidence_ids": ["ev"]}],
                                          "assumptions": [], "uncertainty": [], "risks": []},
                                  usage={"input_tokens": 1, "cached_input_tokens": 0, "output_tokens": 1})
        runtime = AgentRuntime(self.root, self.store, ToolRegistry(), self.profile, self.usage_db)
        outcome = WorkflowOrchestrator(runtime).run(parent, steps, WorkflowBackend())
        self.assertEqual(outcome.status, "complete")
        self.assertEqual(len(outcome.steps), 2)

    def test_elevated_verifier_gets_no_prior_results_after_brahma_relay(self):
        self.profile["required_roles_by_risk"]["elevated"] = ["Vishnu", "Shiva"]
        parent = dict(self.task, task_id="parent", assignment_role="Brahma", risk_tier="elevated",
                      allowed_operations=["inspect", "delegate_role"], allowed_check_ids=[])
        steps = [
            dict(self.task, task_id="builder-step", risk_tier="elevated", allowed_operations=["inspect"], allowed_check_ids=[]),
            dict(self.task, task_id="reconcile-step", assignment_role="Brahma", risk_tier="elevated",
                 allowed_operations=["inspect"], allowed_check_ids=[]),
            dict(self.task, task_id="verifier-step", assignment_role="Shiva", risk_tier="elevated",
                 allowed_operations=["inspect"], allowed_check_ids=[]),
        ]
        class CapturingBackend:
            provider_id = "offline-test"
            model_id = "fixture"
            def __init__(self):
                self.histories = []
            def prepare_request(self, role, capsule, history, tools, request_id, limits):
                self.histories.append((role, history))
                return PreparedModelRequest(request_id, self.provider_id, self.model_id,
                                            canonical_json({"task": capsule["task_id"], "role": role}))
            def invoke(self, request):
                payload = json.loads(request.payload_json)
                result = {"task_id": payload["task"], "agent": payload["role"], "status": "COMPLETE",
                          "findings": ["private builder assessment" if payload["role"] == "Vishnu" else "verified"],
                          "evidence": [{"evidence_id": "ev", "claim": "checked", "source": "test",
                                        "location": "fixture", "verification": "deterministic_check"}],
                          "criteria": [{"criterion_id": "AC-1", "status": "pass", "evidence_ids": ["ev"]}],
                          "assumptions": [], "uncertainty": [], "risks": []}
                return ModelReply(kind="final", provider=request.provider_id, model=request.model_id,
                                  request_id=request.request_id, result=result,
                                  usage={"input_tokens": 1, "cached_input_tokens": 0, "output_tokens": 1})
        backend = CapturingBackend()
        runtime = AgentRuntime(self.root, self.store, ToolRegistry(), self.profile, self.usage_db)
        outcome = WorkflowOrchestrator(runtime).run(parent, steps, backend)
        self.assertEqual(outcome.status, "complete")
        self.assertEqual(backend.histories[0][0], "Vishnu")
        self.assertEqual(backend.histories[1][0], "Brahma")
        self.assertEqual(backend.histories[1][1][0]["result"]["findings"], ["private builder assessment"])
        self.assertEqual(backend.histories[2][0], "Shiva")
        self.assertEqual(backend.histories[2][1], [])

    def test_critical_shiva_backend_must_differ_from_vishnu(self):
        from agent_runtime import WorkflowRejected
        parent = dict(self.task, task_id="parent", assignment_role="Brahma", risk_tier="critical",
                      allowed_operations=["inspect", "delegate_role"], allowed_check_ids=[])
        steps = [
            dict(self.task, task_id="critical-builder", risk_tier="critical", model_profile="coding",
                 allowed_operations=["inspect"], allowed_check_ids=[]),
            dict(self.task, task_id="critical-verifier", assignment_role="Shiva", risk_tier="critical",
                 model_profile="independent_verification", allowed_operations=["inspect"], allowed_check_ids=[]),
        ]
        self.profile["required_roles_by_risk"]["critical"] = ["Vishnu", "Shiva"]
        runtime = AgentRuntime(self.root, self.store, ToolRegistry(), self.profile, self.usage_db)
        orchestrator = WorkflowOrchestrator(runtime)
        same_identity = Backend([])
        with self.assertRaises(WorkflowRejected):
            orchestrator.run(parent, steps, {"coding": same_identity,
                                             "independent_verification": same_identity})
        self.assertEqual(same_identity.requests, [])

    def test_critical_shiva_rejects_explicit_nonverification_profile(self):
        from agent_runtime import CapsuleRejected
        with self.assertRaises(CapsuleRejected):
            AgentRuntime._select_backend(dict(self.task, assignment_role="Shiva", risk_tier="critical",
                                               model_profile="coding"),
                                         {"coding": Backend([]),
                                          "independent_verification": Backend([])})

    def test_critical_shiva_rejects_single_backend_bypass(self):
        from agent_runtime import CapsuleRejected
        task = dict(self.task, assignment_role="Shiva", risk_tier="critical")
        task.pop("model_profile")
        backend = Backend([])
        runtime = AgentRuntime(self.root, self.store, ToolRegistry(), self.profile, self.usage_db)
        with self.assertRaises(CapsuleRejected):
            runtime.run(task, backend)
        self.assertEqual(backend.requests, [])

    def test_critical_shiva_default_profile_can_route_to_distinct_identity(self):
        parent = dict(self.task, task_id="parent", assignment_role="Brahma", risk_tier="critical",
                      allowed_operations=["inspect", "delegate_role"], allowed_check_ids=[])
        verifier_step = dict(self.task, task_id="critical-verifier", assignment_role="Shiva",
                             risk_tier="critical", allowed_operations=["inspect"], allowed_check_ids=[])
        verifier_step.pop("model_profile")
        steps = [
            dict(self.task, task_id="critical-builder", risk_tier="critical", model_profile="coding",
                 allowed_operations=["inspect"], allowed_check_ids=[]),
            verifier_step,
        ]
        self.profile["required_roles_by_risk"]["critical"] = ["Vishnu", "Shiva"]
        runtime = AgentRuntime(self.root, self.store, ToolRegistry(), self.profile, self.usage_db)
        orchestrator = WorkflowOrchestrator(runtime)
        builder = Backend([])
        verifier = Backend([])
        verifier.model_id = "independent-fixture"
        selected = orchestrator._validated_step_backends(
            steps, {"coding": builder, "independent_verification": verifier})
        self.assertIs(selected[0], builder)
        self.assertIs(selected[1], verifier)

    def test_direct_high_risk_reviewer_run_drops_untrusted_prior_results(self):
        for tier in ("elevated", "critical"):
            self.profile["required_roles_by_risk"] = {
                "routine": ["Shiva"], "elevated": ["Shiva"], "critical": ["Shiva"]}
            task = dict(self.task, assignment_role="Shiva", risk_tier=tier)
            task.pop("model_profile")
            result = {"task_id": "task-1", "agent": "Shiva", "status": "BLOCKED", "findings": [],
                      "evidence": [], "criteria": [{"criterion_id": "AC-1", "status": "not_checked", "evidence_ids": []}],
                      "assumptions": [], "uncertainty": [], "risks": []}
            backend = Backend([ModelReply(kind="final", result=result)])
            runtime = AgentRuntime(self.root, self.store, ToolRegistry(), self.profile, self.usage_db)
            selected_backend = (backend if tier == "elevated"
                                else {"independent_verification": backend})
            outcome = runtime.run(task, selected_backend,
                                  prior_results=[{"agent": "Vishnu", "findings": ["builder claim"]}])
            self.assertEqual(outcome.status, "blocked")
            history = json.loads(backend.requests[0].payload_json)["history"]
            self.assertEqual(history, [])

    def test_parent_token_limit_is_aggregate_across_child_steps(self):
        parent = dict(self.task, task_id="parent", assignment_role="Brahma",
                      allowed_operations=["inspect", "delegate_role"], allowed_check_ids=[],
                      execution_limits={"max_input_tokens": 1})
        steps = [
            dict(self.task, task_id="step-one", allowed_operations=["inspect"], allowed_check_ids=[]),
            dict(self.task, task_id="step-two", allowed_operations=["inspect"], allowed_check_ids=[]),
        ]
        def result_for(task_id):
            return {"task_id": task_id, "agent": "Vishnu", "status": "COMPLETE", "findings": [],
                    "evidence": [{"evidence_id": "ev", "claim": "fixture", "source": "test", "location": "test",
                                  "verification": "deterministic_check"}],
                    "criteria": [{"criterion_id": "AC-1", "status": "pass", "evidence_ids": ["ev"]}],
                    "assumptions": [], "uncertainty": [], "risks": []}
        backend = Backend([
            ModelReply(kind="final", result=result_for("step-one"),
                       usage={"input_tokens": 1, "cached_input_tokens": 0, "output_tokens": 1}),
            ModelReply(kind="final", result=result_for("step-two"),
                       usage={"input_tokens": 1, "cached_input_tokens": 0, "output_tokens": 1}),
        ])
        runtime = AgentRuntime(self.root, self.store, ToolRegistry(), self.profile, self.usage_db)
        outcome = WorkflowOrchestrator(runtime).run(parent, steps, backend)
        self.assertEqual(outcome.status, "turn_limit")
        self.assertEqual(len(outcome.steps), 1)
        self.assertEqual(len(backend.requests), 1)

    def test_project_destructive_action_policy_requires_write_approval(self):
        self.profile["approval_required"] = ["destructive_action"]
        write_task = dict(self.task, allowed_operations=["write_assigned_paths"], allowed_check_ids=[])
        registry = ToolRegistry()
        registry.register(ToolSpec(
            "write_source", "Write assigned source file", "write_assigned_paths",
            lambda args, action_id: {"written": True}, {"path": "string"}, frozenset({"path"}),
            path_argument="path", allowed_roles=frozenset({"Vishnu"}),
        ))
        broker = ToolBroker(self.root, registry, self.store, self.profile, self.usage_db, Approval(False))
        run_id = self.broker_run(broker, write_task)
        with self.assertRaises(ApprovalDenied):
            broker.execute(write_task, run_id, {
                "tool_id": "write_source", "call_id": "write-needs-approval", "arguments": {"path": "src/a.py"},
            })

    def test_validate_council_rejects_write_operations_and_single_role_councils(self):
        parent = dict(self.task, task_id="parent", assignment_role="Brahma", risk_tier="elevated",
                      allowed_operations=["inspect", "write_assigned_paths", "delegate_role"], allowed_check_ids=[])
        write_step = dict(self.task, task_id="council-write", assignment_role="Vishnu", risk_tier="elevated",
                          allowed_operations=["inspect", "write_assigned_paths"], allowed_check_ids=[])
        sec_step = dict(self.task, task_id="council-sec", assignment_role="Parvati", risk_tier="elevated",
                        allowed_operations=["inspect"], allowed_check_ids=[])
        runtime = AgentRuntime(self.root, self.store, ToolRegistry(), self.profile, self.usage_db)
        orchestrator = WorkflowOrchestrator(runtime)
        with self.assertRaises(WorkflowRejected):
            orchestrator.validate_council(parent, [write_step, sec_step], council_limits={"max_calls": 4})
        with self.assertRaises(WorkflowRejected):
            orchestrator.validate_council(parent, [sec_step], council_limits={"max_calls": 4})
        same_role = [
            dict(sec_step, task_id="sec-1"),
            dict(sec_step, task_id="sec-2"),
        ]
        with self.assertRaises(WorkflowRejected):
            orchestrator.validate_council(parent, same_role, council_limits={"max_calls": 4})

    def test_validate_council_restricts_routine_step_count_and_requires_limits(self):
        runtime = AgentRuntime(self.root, self.store, ToolRegistry(), self.profile, self.usage_db)
        orchestrator = WorkflowOrchestrator(runtime)
        routine_parent = dict(self.task, task_id="routine-parent", assignment_role="Brahma",
                              allowed_operations=["inspect", "delegate_role"], allowed_check_ids=[])
        s1 = dict(self.task, task_id="s1", assignment_role="Vishvakarma", allowed_operations=["inspect"], allowed_check_ids=[])
        s2 = dict(self.task, task_id="s2", assignment_role="Parvati", allowed_operations=["inspect"], allowed_check_ids=[])
        with self.assertRaises(WorkflowRejected):
            orchestrator.validate_council(routine_parent, [s1, s2], council_limits={"max_calls": 4})

        elevated_parent = dict(routine_parent, task_id="elev-parent", risk_tier="elevated")
        elev_s1 = dict(s1, risk_tier="elevated")
        elev_s2 = dict(s2, risk_tier="elevated")
        with self.assertRaises(WorkflowRejected):
            orchestrator.validate_council(elevated_parent, [elev_s1, elev_s2])

        roles = ("Brahma", "Saraswati", "Vishvakarma", "Vishnu", "Shiva", "Parvati", "Brahma")
        too_many = [dict(elev_s1, task_id=f"s-{i}", assignment_role=r) for i, r in enumerate(roles)]
        with self.assertRaises(WorkflowRejected):
            orchestrator.validate_council(elevated_parent, too_many, council_limits={"max_calls": 20})

    def test_round2_resolves_round1_dissent_without_human_gate_when_unconfigured(self):
        parent = dict(self.task, task_id="parent", assignment_role="Brahma", risk_tier="elevated",
                      allowed_operations=["inspect", "propose_design", "delegate_role"], allowed_check_ids=[])
        steps = [
            dict(self.task, task_id="council-arch", assignment_role="Vishvakarma", risk_tier="elevated",
                 model_profile="reasoning", allowed_operations=["inspect", "propose_design"], allowed_check_ids=[]),
            dict(self.task, task_id="council-sec", assignment_role="Parvati", risk_tier="elevated",
                 model_profile="security_review", allowed_operations=["inspect"], allowed_check_ids=[]),
        ]

        class ResolvingCouncilBackend:
            provider_id = "offline-test"
            model_id = "council-fixture"

            def __init__(self):
                self.calls = []

            def prepare_request(self, role, capsule, history, tools, request_id, limits):
                self.calls.append((role, history))
                return PreparedModelRequest(request_id, self.provider_id, self.model_id,
                                            canonical_json({"task": capsule["task_id"], "role": role}))

            def invoke(self, request):
                payload = json.loads(request.payload_json)
                is_round2 = len(self.calls) > 2
                # Parvati objects in Round 1, then agrees in Round 2 after seeing Vishvakarma's brief.
                r1_dissent = (not is_round2) and payload["role"] == "Parvati"
                return ModelReply(
                    kind="final", provider=request.provider_id, model=request.model_id,
                    request_id=request.request_id,
                    result={"task_id": payload["task"], "agent": payload["role"], "status": "COMPLETE",
                            "findings": [f"{payload['role']} brief"],
                            "evidence": [{"evidence_id": "ev", "claim": "inspected", "source": "test",
                                          "location": "src", "verification": "deterministic_check"}],
                            "criteria": [{"criterion_id": "AC-1", "status": "pass", "evidence_ids": ["ev"]}],
                            "assumptions": [], "uncertainty": [], "risks": [],
                            "council_position": {
                                "proposed_option": "Signed token check",
                                "agreement_status": "disagree" if r1_dissent else ("agree" if is_round2 else "propose"),
                                "rationale": "Initial security question" if r1_dissent else f"{payload['role']} aligned",
                                "unresolved_objections": ["Clarify token validation"] if r1_dissent else [],
                                "evidence_ids": ["ev"],
                            }},
                    usage={"input_tokens": 2, "cached_input_tokens": 0, "output_tokens": 3},
                )

        backend = ResolvingCouncilBackend()
        runtime = AgentRuntime(self.root, self.store, ToolRegistry(), self.profile, self.usage_db)
        outcome = WorkflowOrchestrator(runtime).run_council(parent, steps, backend, council_limits={"max_calls": 6})
        self.assertEqual(outcome.status, "aligned")
        self.assertFalse(outcome.needs_human_gate)
        self.assertEqual(outcome.disagreements, [])
        self.assertEqual(len(outcome.round1), 2)
        self.assertEqual(len(outcome.round2), 2)
        self.assertEqual(len(outcome.run_ids), 4)
        self.assertIsNotNone(outcome.council_run_id)
        self.assertIsNotNone(outcome.consensus_digest)
        self.assertEqual(backend.calls[0][1], [])
        self.assertEqual(backend.calls[1][1], [])
        self.assertEqual(backend.calls[2][1][0]["result"]["agent"], "Parvati")
        self.assertEqual(backend.calls[3][1][0]["result"]["agent"], "Vishvakarma")

    def test_complete_status_with_disagree_or_missing_position_triggers_human_gate(self):
        parent = dict(self.task, task_id="parent", assignment_role="Brahma", risk_tier="elevated",
                      allowed_operations=["inspect", "propose_design", "delegate_role"], allowed_check_ids=[])
        steps = [
            dict(self.task, task_id="council-arch", assignment_role="Vishvakarma", risk_tier="elevated",
                 model_profile="reasoning", allowed_operations=["inspect", "propose_design"], allowed_check_ids=[]),
            dict(self.task, task_id="council-sec", assignment_role="Parvati", risk_tier="elevated",
                 model_profile="security_review", allowed_operations=["inspect"], allowed_check_ids=[]),
        ]

        class ObjectionWhileCompleteBackend:
            provider_id = "offline-test"
            model_id = "council-fixture"

            def __init__(self, omit_position=False):
                self.turn = 0
                self.omit_position = omit_position

            def prepare_request(self, role, capsule, history, tools, request_id, limits):
                self.turn += 1
                return PreparedModelRequest(request_id, self.provider_id, self.model_id,
                                            canonical_json({"task": capsule["task_id"], "role": role, "turn": self.turn}))

            def invoke(self, request):
                payload = json.loads(request.payload_json)
                is_round2 = payload["turn"] > 2
                result = {"task_id": payload["task"], "agent": payload["role"], "status": "COMPLETE",
                          "findings": ["Completed review"],
                          "evidence": [{"evidence_id": "ev", "claim": "inspected", "source": "test",
                                        "location": "src", "verification": "deterministic_check"}],
                          "criteria": [{"criterion_id": "AC-1", "status": "pass", "evidence_ids": ["ev"]}],
                          "assumptions": [], "uncertainty": [], "risks": ["Residual risk note"]}
                if not (self.omit_position and is_round2 and payload["role"] == "Parvati"):
                    disagree = is_round2 and payload["role"] == "Parvati"
                    result["council_position"] = {
                        "proposed_option": "Require mTLS" if payload["role"] == "Parvati" else "Use API key",
                        "agreement_status": "disagree" if disagree else ("agree" if is_round2 else "propose"),
                        "rationale": "Auth boundary risk" if disagree else "Aligned",
                        "unresolved_objections": ["Endpoint lacks auth check"] if disagree else [],
                        "evidence_ids": ["ev"],
                    }
                return ModelReply(kind="final", provider=request.provider_id, model=request.model_id,
                                  request_id=request.request_id, result=result,
                                  usage={"input_tokens": 1, "cached_input_tokens": 0, "output_tokens": 1})

        runtime = AgentRuntime(self.root, self.store, ToolRegistry(), self.profile, self.usage_db)
        outcome_disagree = WorkflowOrchestrator(runtime).run_council(
            parent, steps, ObjectionWhileCompleteBackend(), council_limits={"max_calls": 6})
        self.assertEqual(outcome_disagree.status, "needs_human_gate")
        self.assertTrue(outcome_disagree.needs_human_gate)
        self.assertTrue(any("Endpoint lacks auth check" in item for item in outcome_disagree.disagreements))
        self.assertEqual(validate_5w2h_brief(outcome_disagree.brief_5w2h), [])
        self.assertIn("tradeoffs", outcome_disagree.brief_5w2h)
        self.assertIn("unresolved_risks", outcome_disagree.brief_5w2h)
        self.assertEqual(outcome_disagree.usage_report["complete_model_calls"], 4)
        self.assertEqual(outcome_disagree.usage_report["reported_tokens"], 8)

        outcome_missing = WorkflowOrchestrator(runtime).run_council(
            parent, steps, ObjectionWhileCompleteBackend(omit_position=True), council_limits={"max_calls": 6})
        self.assertEqual(outcome_missing.status, "needs_human_gate")
        self.assertTrue(any("missing explicit council_position" in item for item in outcome_missing.disagreements))

    def test_implementation_blocked_on_forged_stale_or_unapproved_council_and_aggregates_usage(self):
        from agent_runtime import CouncilOutcome
        self.profile["approval_required"] = ["material_architecture_decision"]
        self.profile["required_roles_by_risk"]["elevated"] = ["Vishnu"]
        parent = dict(self.task, task_id="parent", assignment_role="Brahma", risk_tier="elevated",
                      allowed_operations=["inspect", "propose_design", "delegate_role"], allowed_check_ids=[])
        council_steps = [
            dict(self.task, task_id="council-arch", assignment_role="Vishvakarma", risk_tier="elevated",
                 model_profile="reasoning", allowed_operations=["inspect", "propose_design"], allowed_check_ids=[]),
            dict(self.task, task_id="council-sec", assignment_role="Parvati", risk_tier="elevated",
                 model_profile="security_review", allowed_operations=["inspect"], allowed_check_ids=[]),
        ]
        build_steps = [
            dict(self.task, task_id="build-step", assignment_role="Vishnu", risk_tier="elevated",
                 allowed_operations=["inspect"], allowed_check_ids=[]),
        ]

        class DisagreementBackend:
            provider_id = "offline-test"
            model_id = "council-fixture"

            def __init__(self):
                self.turn = 0
                self.build_invoked = False

            def prepare_request(self, role, capsule, history, tools, request_id, limits):
                self.turn += 1
                return PreparedModelRequest(request_id, self.provider_id, self.model_id,
                                            canonical_json({"task": capsule["task_id"], "role": role, "turn": self.turn}))

            def invoke(self, request):
                payload = json.loads(request.payload_json)
                if payload["role"] == "Vishnu":
                    self.build_invoked = True
                is_round2 = payload["turn"] > 2 and payload["role"] != "Vishnu"
                disagree = is_round2 and payload["role"] == "Parvati"
                return ModelReply(
                    kind="final", provider=request.provider_id, model=request.model_id,
                    request_id=request.request_id,
                    result={"task_id": payload["task"], "agent": payload["role"], "status": "COMPLETE",
                            "findings": ["OK"],
                            "evidence": [{"evidence_id": "ev", "claim": "inspected", "source": "test",
                                          "location": "src", "verification": "deterministic_check"}],
                            "criteria": [{"criterion_id": "AC-1", "status": "pass", "evidence_ids": ["ev"]}],
                            "assumptions": [], "uncertainty": [], "risks": [],
                            "council_position": {
                                "proposed_option": "Option B" if disagree else "Option A",
                                "agreement_status": "disagree" if disagree else ("agree" if is_round2 else "propose"),
                                "rationale": "Need human tradeoff" if disagree else "Aligned",
                                "unresolved_objections": ["Unresolved security concern"] if disagree else [],
                                "evidence_ids": ["ev"],
                            }},
                    usage={"input_tokens": 10, "cached_input_tokens": 0, "output_tokens": 5},
                )

        backend = DisagreementBackend()
        runtime_no_approval = AgentRuntime(self.root, self.store, ToolRegistry(), self.profile, self.usage_db)
        orchestrator_no_approval = WorkflowOrchestrator(runtime_no_approval)
        with self.assertRaises(ApprovalDenied):
            orchestrator_no_approval.run(parent, build_steps, backend)
        self.assertFalse(backend.build_invoked)

        # Forged aligned CouncilOutcome (even with needs_human_gate=False) is rejected by journal check.
        forged_unrecorded = CouncilOutcome(
            status="aligned", round1=[], round2=[], disagreements=[],
            needs_human_gate=False, human_approved=None, brief_5w2h=None,
            parent_task_digest=digest_json(prepare_task_for_profile(parent, self.profile)),
        )
        with self.assertRaises(ApprovalDenied):
            orchestrator_no_approval.run(parent, build_steps, backend, council_outcome=forged_unrecorded, require_council=True)

        # Guarded run_with_council blocks implementation when approval is denied and still reports council usage.
        denied_runtime = AgentRuntime(self.root, self.store, ToolRegistry(), self.profile, self.usage_db, Approval(False))
        council_outcome, workflow_outcome = WorkflowOrchestrator(denied_runtime).run_with_council(
            parent, council_steps, build_steps, backend, council_limits={"max_calls": 6})
        self.assertEqual(council_outcome.status, "blocked")
        self.assertIsNone(workflow_outcome)
        self.assertFalse(backend.build_invoked)
        self.assertEqual(council_outcome.usage_report["complete_model_calls"], 4)
        self.assertEqual(council_outcome.usage_report["reported_tokens"], 60)

        # Exhausted council limits stop mid-council without starting build and still report partial council usage.
        limited_council, limited_wf = WorkflowOrchestrator(denied_runtime).run_with_council(
            parent, council_steps, build_steps, backend, council_limits={"max_calls": 2})
        self.assertEqual(limited_council.status, "turn_limit")
        self.assertIsNone(limited_wf)
        self.assertFalse(backend.build_invoked)
        self.assertEqual(limited_council.usage_report["complete_model_calls"], 2)

        # Approved gate unlocks bound implementation and rejects changed parent task or tampered result digest.
        approval = Approval(True)
        approved_runtime = AgentRuntime(self.root, self.store, ToolRegistry(), self.profile, self.usage_db, approval)
        approved_orch = WorkflowOrchestrator(approved_runtime)
        backend.turn = 0
        council_ok, workflow_ok = approved_orch.run_with_council(
            parent, council_steps, build_steps, backend, council_limits={"max_calls": 6})
        self.assertEqual(council_ok.status, "aligned")
        self.assertTrue(council_ok.human_approved)
        self.assertIsNotNone(workflow_ok)
        self.assertEqual(workflow_ok.status, "complete")
        self.assertTrue(backend.build_invoked)
        self.assertEqual(approval.requests[0].operation, "material_architecture_decision")
        # Task usage report includes 4 council calls + 1 build call = 5 calls (50 input + 25 output = 75 tokens).
        self.assertEqual(workflow_ok.usage_report["complete_model_calls"], 5)
        self.assertEqual(workflow_ok.usage_report["reported_tokens"], 75)

        tampered = __import__("copy").deepcopy(council_ok)
        tampered.round2[0].result["findings"] = ["tampered post-hoc"]
        with self.assertRaises(ApprovalDenied):
            approved_orch.run(parent, build_steps, backend, council_outcome=tampered, require_council=True)

        changed_parent = dict(parent, objective="Different widened objective")
        with self.assertRaises(WorkflowRejected):
            approved_orch.run(changed_parent, build_steps, backend, council_outcome=council_ok, require_council=True)

    def test_parent_execution_limit_is_shared_across_council_and_implementation(self):
        self.profile["required_roles_by_risk"]["elevated"] = ["Vishnu"]
        parent = dict(self.task, task_id="shared-limit-parent", assignment_role="Brahma", risk_tier="elevated",
                      allowed_operations=["inspect", "propose_design", "delegate_role"], allowed_check_ids=[],
                      execution_limits={"max_calls": 4})
        council_steps = [
            dict(self.task, task_id="council-arch", assignment_role="Vishvakarma", risk_tier="elevated",
                 model_profile="reasoning", allowed_operations=["inspect", "propose_design"], allowed_check_ids=[]),
            dict(self.task, task_id="council-sec", assignment_role="Parvati", risk_tier="elevated",
                 model_profile="security_review", allowed_operations=["inspect"], allowed_check_ids=[]),
        ]
        build_steps = [
            dict(self.task, task_id="build-step", assignment_role="Vishnu", risk_tier="elevated",
                 allowed_operations=["inspect"], allowed_check_ids=[]),
        ]

        class SharedBudgetBackend:
            provider_id = "offline-test"
            model_id = "council-fixture"

            def __init__(self):
                self.calls = 0
                self.build_invoked = False

            def prepare_request(self, role, capsule, history, tools, request_id, limits):
                return PreparedModelRequest(request_id, self.provider_id, self.model_id,
                                            canonical_json({"task": capsule["task_id"], "role": role}))

            def invoke(self, request):
                self.calls += 1
                payload = json.loads(request.payload_json)
                if payload["role"] == "Vishnu":
                    self.build_invoked = True
                is_round2 = self.calls > 2
                return ModelReply(
                    kind="final", provider=request.provider_id, model=request.model_id,
                    request_id=request.request_id,
                    result={"task_id": payload["task"], "agent": payload["role"], "status": "COMPLETE",
                            "findings": ["OK"],
                            "evidence": [{"evidence_id": "ev", "claim": "inspected", "source": "test",
                                          "location": "src", "verification": "deterministic_check"}],
                            "criteria": [{"criterion_id": "AC-1", "status": "pass", "evidence_ids": ["ev"]}],
                            "assumptions": [], "uncertainty": [], "risks": [],
                            "council_position": {
                                "proposed_option": "Option A",
                                "agreement_status": "agree" if is_round2 else "propose",
                                "rationale": "Aligned",
                                "unresolved_objections": [],
                                "evidence_ids": ["ev"],
                            }},
                    usage={"input_tokens": 5, "cached_input_tokens": 0, "output_tokens": 5},
                )

        backend = SharedBudgetBackend()
        runtime = AgentRuntime(self.root, self.store, ToolRegistry(), self.profile, self.usage_db)
        council_outcome, workflow_outcome = WorkflowOrchestrator(runtime).run_with_council(
            parent, council_steps, build_steps, backend)
        self.assertEqual(council_outcome.status, "aligned")
        self.assertIsNotNone(workflow_outcome)
        self.assertEqual(workflow_outcome.status, "turn_limit")
        self.assertFalse(backend.build_invoked)
        self.assertEqual(backend.calls, 4)
        self.assertEqual(workflow_outcome.usage_report["complete_model_calls"], 4)

    def test_5w2h_brief_validation_enforces_distinct_why_and_decision_context(self):
        valid = build_5w2h_brief(
            who="Maintainer", what="Choose auth option", when="Before sprint",
            where="src/auth", why="Prevent token forgery", how="Use signed short-lived tokens",
            decision_requested="Approve Option A or Option B",
            options=["Option A: short-lived JWT", "Option B: opaque token"],
            evidence_refs=["council-arch:ev"],
            how_much="2 endpoints affected",
            tradeoffs=["JWT reduces DB lookups"],
            unresolved_risks=["Key rotation cadence"],
        )
        self.assertEqual(validate_5w2h_brief(valid), [])
        self.assertTrue(validate_5w2h_brief(dict(valid, how=valid["why"])))
        for missing_key in ("when", "decision_requested", "options", "evidence_refs"):
            invalid = dict(valid)
            invalid.pop(missing_key)
            self.assertTrue(validate_5w2h_brief(invalid))


if __name__ == "__main__":
    unittest.main()
