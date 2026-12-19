import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from policy_gate import authorize_operation


class PolicyGateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "src").mkdir()
        self.task = {
            "task_id": "task-1", "objective": "edit one module", "risk_tier": "routine",
            "data_classification": "internal", "assignment_role": "Vishnu",
            "allowed_paths": ["src"], "allowed_operations": ["inspect", "write_assigned_paths", "run_checks"],
            "allowed_check_ids": ["unit-tests"],
            "acceptance_criteria": [{"criterion_id": "AC-1", "description": "change is present"}],
            "dependencies": [],
        }

    def test_allows_role_operation_and_scoped_path(self):
        result = authorize_operation(self.task, "write_assigned_paths", self.root, "src/module.py")
        self.assertTrue(result["allowed"])

    def test_allows_child_file_under_explicit_nonexistent_directory_scope(self):
        self.task["allowed_paths"] = ["src/new_package/"]
        result = authorize_operation(self.task, "write_assigned_paths", self.root, "src/new_package/module.py")
        self.assertTrue(result["allowed"])

    def test_missing_file_scope_does_not_implicitly_grant_directory_scope(self):
        self.task["allowed_paths"] = ["src/new_module.py"]
        result = authorize_operation(self.task, "write_assigned_paths", self.root, "src/new_module.py/subfile.py")
        self.assertFalse(result["allowed"])

    def test_denies_path_escape(self):
        result = authorize_operation(self.task, "write_assigned_paths", self.root, "../outside.py")
        self.assertFalse(result["allowed"])

    def test_denies_path_outside_scope(self):
        result = authorize_operation(self.task, "inspect", self.root, "other/file.py")
        self.assertFalse(result["allowed"])

    def test_denies_wrong_role_operation(self):
        result = authorize_operation(self.task, "delegate_role", self.root)
        self.assertFalse(result["allowed"])

    def test_check_id_must_be_allowlisted(self):
        denied = authorize_operation(self.task, "run_checks", self.root, "src", "shell")
        allowed = authorize_operation(self.task, "run_checks", self.root, "src", "unit-tests")
        self.assertFalse(denied["allowed"])
        self.assertTrue(allowed["allowed"])

    def test_invalid_capsule_fails_closed(self):
        self.task["allowed_operations"].append("execute_arbitrary_shell")
        result = authorize_operation(self.task, "inspect", self.root, "src")
        self.assertFalse(result["allowed"])
        self.assertIn("invalid task capsule", result["reason"])

    def test_symlink_escape_is_denied_when_symlinks_are_available(self):
        outside = Path(self.temp.name).parent / (Path(self.temp.name).name + "-outside")
        outside.mkdir()
        self.addCleanup(lambda: outside.rmdir())
        link = self.root / "src" / "escape"
        try:
            link.symlink_to(outside, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("directory symlinks are unavailable")
        result = authorize_operation(self.task, "write_assigned_paths", self.root, "src/escape/file.py")
        self.assertFalse(result["allowed"])


if __name__ == "__main__":
    unittest.main()
