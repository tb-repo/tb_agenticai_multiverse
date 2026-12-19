import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from codex_adapter import to_event


class CodexAdapterTests(unittest.TestCase):
    def setUp(self):
        self.config = {"project_id": "sample", "provider_id": "openai", "rate_key": "standard"}

    def test_model_usage_maps_documented_canonical_counts(self):
        event = to_event({"hook_event_name": "PostModelRequest", "turn_id": "turn-1",
            "model": "model-x", "agent_type": "Brahma",
            "token_usage": {"input_tokens": 120, "cached_input_tokens": 20, "output_tokens": 30}}, self.config)
        self.assertEqual(event["usage_status"], "complete")
        self.assertEqual(event["input_tokens"], 120)
        self.assertEqual(event["cached_input_tokens"], 20)
        self.assertEqual(event["output_tokens"], 30)
        self.assertNotIn("prompt", event)
        self.assertNotIn("completion", event)

    def test_missing_or_unrecognized_token_usage_is_not_guessed(self):
        event = to_event({"hook_event_name": "PostModelRequest", "turn_id": "turn-1",
            "model": "model-x", "token_usage": {"prompt_tokens": 100, "completion_tokens": 20}}, self.config)
        self.assertEqual(event["usage_status"], "unavailable")
        self.assertIsNone(event["input_tokens"])

    def test_tool_event_excludes_tool_content_and_does_not_assume_zero_cost(self):
        event = to_event({"hook_event_name": "PostToolUse", "turn_id": "turn-1",
            "tool_use_id": "tool-1", "tool_name": "Bash",
            "tool_input": {"command": "secret command"}, "tool_response": "sensitive output"}, self.config)
        self.assertEqual(event["usage_status"], "not_applicable")
        self.assertEqual(event["action_type"], "tool")
        self.assertNotIn("provider_reported_cost_usd", event)
        self.assertNotIn("tool_input", event)
        self.assertNotIn("tool_response", event)

    def test_unmapped_hook_event_is_ignored(self):
        self.assertIsNone(to_event({"hook_event_name": "SessionStart"}, self.config))

    def test_host_request_id_produces_stable_event_id(self):
        payload = {"hook_event_name": "PostModelRequest", "turn_id": "turn-1",
            "request_id": "request-7", "model": "model-x",
            "token_usage": {"input_tokens": 12, "cached_input_tokens": 2, "output_tokens": 3}}
        first = to_event(payload, self.config)
        second = to_event(payload, self.config)
        self.assertEqual(first["event_id"], second["event_id"])
        self.assertEqual(first["action_id"], "request-7")


if __name__ == "__main__":
    unittest.main()
