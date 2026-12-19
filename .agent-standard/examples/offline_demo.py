"""Run a synthetic, deterministic workflow with no provider or network calls."""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agent_runtime import AgentRuntime, ModelReply, PreparedModelRequest, RuntimeStore, ToolRegistry, canonical_json  # noqa: E402


class FixtureBackend:
    provider_id = "offline-demo"
    model_id = "synthetic-fixture"

    def prepare_request(self, role, capsule, history, tools, request_id, limits):
        return PreparedModelRequest(request_id, self.provider_id, self.model_id, canonical_json({
            "role": role, "capsule": capsule, "history": history, "tools": tools, "limits": limits,
        }))

    def invoke(self, request):
        request_data = json.loads(request.payload_json)
        role, capsule = request_data["role"], request_data["capsule"]
        return ModelReply(kind="final", provider=self.provider_id, model=self.model_id,
                          request_id=request.request_id, usage={
            "input_tokens": 0, "cached_input_tokens": 0, "output_tokens": 0,
        }, result={
            "task_id": capsule["task_id"], "agent": role, "status": "COMPLETE",
            "findings": ["This is synthetic output from the offline demonstration."],
            "evidence": [{"evidence_id": "demo-evidence", "claim": "The fixture backend returned a normalized result.",
                         "source": "offline demo fixture", "location": "examples/offline_demo.py",
                         "verification": "deterministic_check"}],
            "criteria": [{"criterion_id": "demo-criterion", "status": "pass", "evidence_ids": ["demo-evidence"]}],
            "assumptions": [], "uncertainty": [], "risks": [],
        })


def main() -> int:
    workspace = Path(__file__).resolve().parents[2]
    task = {
        "task_id": "offline-demo-task", "objective": "Demonstrate the provider-neutral runtime locally.",
        "risk_tier": "routine", "data_classification": "public", "assignment_role": "Vishnu",
        "model_profile": "fast_low_cost", "allowed_paths": [".agent-standard/examples"],
        "allowed_operations": ["inspect"], "allowed_check_ids": [],
        "acceptance_criteria": [{"criterion_id": "demo-criterion", "description": "Return a schema-valid synthetic result."}],
        "dependencies": [], "constraints": ["Synthetic demonstration only."], "repository_context": [],
    }
    with tempfile.TemporaryDirectory(prefix="agent-runtime-demo-") as temp_dir:
        store = RuntimeStore(Path(temp_dir) / "runtime.sqlite3")
        profile = {
            "profile_version": 2, "project_id": "offline-demo", "risk_tier": "routine",
            "data_classification": "public", "approval_required": [],
            "optional_task_limits": {"max_calls": None, "max_input_tokens": None,
                                     "max_output_tokens": None, "max_elapsed_seconds": None},
            "cost_reporting": "on_demand",
            "required_roles_by_risk": {"routine": ["Vishnu"], "elevated": ["Vishnu"], "critical": ["Vishnu"]},
        }
        outcome = AgentRuntime(workspace, store, ToolRegistry(), profile, Path(temp_dir) / "usage.sqlite3").run(task, FixtureBackend())
    print(json.dumps({"demo_only": True, "status": outcome.status, "model_turns": outcome.model_turns,
                      "tool_calls": outcome.tool_calls, "result": outcome.result}, indent=2))
    return 0 if outcome.status == "complete" else 1


if __name__ == "__main__":
    raise SystemExit(main())
