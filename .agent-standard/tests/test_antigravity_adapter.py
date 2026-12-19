import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from antigravity_adapter import to_event


class AntigravityAdapterTests(unittest.TestCase):
    def setUp(self):
        self.config = {"project_id": "sample", "provider_id": "google", "rate_key": "standard"}

    def test_post_invocation_is_marked_unavailable_without_documented_token_counts(self):
        event = to_event({"hookEventName": "PostInvocation", "conversationId": "conv-1",
            "invocationNum": 2, "modelName": "gemini-model", "lastUserInput": "private prompt"}, self.config)
        self.assertEqual(event["usage_status"], "unavailable")
        self.assertIsNone(event["input_tokens"])
        self.assertNotIn("lastUserInput", event)

    def test_tool_event_does_not_persist_call_arguments_or_results(self):
        event = to_event({"hookEventName": "PostToolUse", "conversationId": "conv-1",
            "toolCall": {"id": "tool-1", "name": "run_command", "args": {"CommandLine": "private"}},
            "toolCallResult": {"content": "private output"}}, self.config)
        self.assertEqual(event["action_type"], "tool")
        self.assertEqual(event["usage_status"], "not_applicable")
        self.assertNotIn("args", event)
        self.assertNotIn("toolCallResult", event)

    def test_unrelated_hook_is_ignored(self):
        self.assertIsNone(to_event({"hookEventName": "SessionStart"}, self.config))

    def test_invocation_number_produces_stable_event_id(self):
        payload = {"hookEventName": "PostInvocation", "conversationId": "conv-1",
                   "invocationNum": 17, "modelName": "model-x"}
        first = to_event(payload, self.config)
        second = to_event(payload, self.config)
        self.assertEqual(first["event_id"], second["event_id"])
        self.assertEqual(first["action_id"], "17")


if __name__ == "__main__":
    unittest.main()
