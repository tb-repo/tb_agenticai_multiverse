import unittest
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from contract_validation import validate_agent_result, validate_project_profile, validate_task_capsule


def project_profile():
    return {
        "profile_version": 2, "project_id": "test-project", "risk_tier": "routine",
        "data_classification": "internal", "approval_required": ["destructive_action"],
        "optional_task_limits": {"max_calls": None, "max_input_tokens": 1000,
                                 "max_output_tokens": None, "max_elapsed_seconds": 30},
        "cost_reporting": "on_demand",
        "required_roles_by_risk": {"routine": ["Brahma", "Vishnu"],
                                   "elevated": ["Brahma", "Vishnu", "Shiva", "Parvati"],
                                   "critical": ["Brahma", "Vishvakarma", "Vishnu", "Shiva", "Parvati"]},
    }


def capsule():
    return {
        "task_id": "task-1",
        "objective": "Implement a bounded change",
        "risk_tier": "routine",
        "data_classification": "internal",
        "assignment_role": "Vishnu",
        "allowed_paths": ["src"],
        "allowed_operations": ["inspect", "write_assigned_paths"],
        "acceptance_criteria": [
            {"criterion_id": "AC-1", "description": "The change meets its requirement"}
        ],
        "dependencies": [],
    }


def complete_result():
    return {
        "task_id": "task-1",
        "agent": "Vishnu",
        "status": "COMPLETE",
        "findings": ["Implemented the change"],
        "evidence": [{
            "evidence_id": "E-1", "claim": "The change is present", "source": "src/module.py",
            "location": "module.py", "verification": "direct",
        }],
        "criteria": [{"criterion_id": "AC-1", "status": "pass", "evidence_ids": ["E-1"]}],
        "assumptions": [],
        "uncertainty": [],
        "risks": [],
    }


class ContractValidationTests(unittest.TestCase):
    def test_validates_project_profile(self):
        self.assertEqual(validate_project_profile(project_profile()), [])

    def test_rejects_project_profile_with_unknown_approval_category(self):
        profile = project_profile()
        profile["approval_required"].append("approve_all")
        self.assertTrue(validate_project_profile(profile))

    def test_rejects_project_profile_with_no_required_roles(self):
        profile = project_profile()
        profile["required_roles_by_risk"]["critical"] = []
        self.assertTrue(validate_project_profile(profile))

    def test_valid_capsule_is_accepted(self):
        self.assertEqual(validate_task_capsule(capsule()), [])

    def test_cost_threshold_cannot_be_added_as_task_execution_limit(self):
        task = capsule()
        task["execution_limits"] = {"max_cost_usd": "1.00"}
        errors = validate_task_capsule(task)
        self.assertTrue(any("execution_limits" in error for error in errors))

    def test_task_identifier_and_acceptance_text_reject_whitespace_only(self):
        task = capsule()
        task["task_id"] = "   "
        self.assertTrue(validate_task_capsule(task))
        task = capsule()
        task["acceptance_criteria"][0]["criterion_id"] = "  "
        self.assertTrue(validate_task_capsule(task))

    def test_run_checks_requires_nonempty_allowlist(self):
        task = capsule()
        task["allowed_operations"].append("run_checks")
        task["allowed_check_ids"] = []
        self.assertTrue(any("allowed_check_ids must be non-empty" in error for error in validate_task_capsule(task)))

    def test_invalid_unhashable_role_is_reported_not_raised(self):
        task = capsule()
        task["assignment_role"] = ["Vishnu"]
        self.assertTrue(validate_task_capsule(task))

    def test_complete_requires_passed_criteria_with_resolved_evidence(self):
        self.assertEqual(validate_agent_result(complete_result(), capsule()), [])
        result = complete_result()
        result["criteria"][0]["evidence_ids"] = ["missing"]
        self.assertTrue(any("unknown evidence" in error for error in validate_agent_result(result, capsule())))

    def test_complete_cannot_skip_task_criteria(self):
        result = complete_result()
        result["criteria"] = []
        self.assertTrue(any("COMPLETE requires" in error for error in validate_agent_result(result, capsule())))

    def test_unverified_evidence_cannot_support_pass(self):
        result = complete_result()
        result["evidence"][0]["verification"] = "unverified"
        self.assertTrue(any("unverified evidence" in error for error in validate_agent_result(result, capsule())))

    def test_duplicate_evidence_ids_are_rejected(self):
        result = complete_result()
        result["evidence"].append(dict(result["evidence"][0]))
        self.assertTrue(any("duplicate evidence_id" in error for error in validate_agent_result(result, capsule())))

    def test_unsupported_evidence_fields_are_rejected(self):
        result = complete_result()
        result["evidence"][0]["prompt"] = "untrusted extra field"
        self.assertTrue(any("unsupported fields" in error for error in validate_agent_result(result, capsule())))

    def test_observed_timestamp_must_be_timezone_aware_iso_datetime(self):
        result = complete_result()
        result["evidence"][0]["observed_at_utc"] = "yesterday"
        self.assertTrue(any("observed_at_utc" in error for error in validate_agent_result(result, capsule())))

    def test_observed_timestamp_must_include_rfc3339_seconds(self):
        result = complete_result()
        result["evidence"][0]["observed_at_utc"] = "2026-12-12T12:00Z"
        self.assertTrue(any("observed_at_utc" in error for error in validate_agent_result(result, capsule())))

    def test_malformed_check_status_is_reported_not_raised(self):
        result = complete_result()
        task = capsule()
        task["allowed_operations"].append("run_checks")
        task["allowed_check_ids"] = ["unit-tests"]
        result["checks_run"] = [{"check_id": "unit-tests", "status": []}]
        self.assertTrue(validate_agent_result(result, task))

    def test_check_results_must_use_task_allowlisted_check_id(self):
        task = capsule()
        task["allowed_operations"].append("run_checks")
        task["allowed_check_ids"] = ["unit-tests"]
        result = complete_result()
        result["checks_run"] = [{"check_id": "arbitrary-shell", "status": "passed"}]
        self.assertTrue(any("checks_run[0] is invalid" in error for error in validate_agent_result(result, task)))

    def test_check_results_cannot_attach_arbitrary_command_text(self):
        task = capsule()
        task["allowed_operations"].append("run_checks")
        task["allowed_check_ids"] = ["unit-tests"]
        result = complete_result()
        result["checks_run"] = [{"check_id": "unit-tests", "status": "passed", "command": "arbitrary shell"}]
        self.assertTrue(any("checks_run[0] is invalid" in error for error in validate_agent_result(result, task)))

    def test_check_evidence_must_resolve_to_result_evidence(self):
        task = capsule()
        task["allowed_operations"].append("run_checks")
        task["allowed_check_ids"] = ["unit-tests"]
        result = complete_result()
        result["checks_run"] = [{"check_id": "unit-tests", "status": "passed", "evidence_ids": ["missing"]}]
        self.assertTrue(any("references unknown evidence" in error for error in validate_agent_result(result, task)))

    def test_council_position_requires_consistent_agreement_and_objections(self):
        task = capsule()
        disagree = complete_result()
        disagree["council_position"] = {
            "proposed_option": "Option A",
            "agreement_status": "disagree",
            "rationale": "Trust boundary issue",
            "unresolved_objections": [],
            "evidence_ids": ["ev-1"],
        }
        self.assertTrue(any("unresolved_objections must be non-empty" in err for err in validate_agent_result(disagree, task)))

        agree = complete_result()
        agree["council_position"] = {
            "proposed_option": "Option A",
            "agreement_status": "agree",
            "rationale": "Aligned",
            "unresolved_objections": ["Still worried"],
            "evidence_ids": ["ev-1"],
        }
        self.assertTrue(any("unresolved_objections must be empty" in err for err in validate_agent_result(agree, task)))

    def test_council_position_requires_verified_evidence_and_proposed_option(self):
        task = capsule()
        result = complete_result()
        result["council_position"] = {
            "proposed_option": " ",
            "agreement_status": "agree",
            "rationale": "Aligned",
            "unresolved_objections": [],
            "evidence_ids": [],
        }
        errors = validate_agent_result(result, task)
        self.assertTrue(any("proposed_option" in err for err in errors))
        self.assertTrue(any("verified evidence_ids" in err for err in errors))


if __name__ == "__main__":
    unittest.main()
