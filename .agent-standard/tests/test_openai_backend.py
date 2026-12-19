import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agent_runtime import (  # noqa: E402
    AgentRuntime,
    PreparedModelRequest,
    RuntimeStore,
    ToolRegistry,
    ToolSpec,
    canonical_json,
)
from openai_backend import OpenAIBackendError, OpenAIResponsesBackend, _NoRedirectHandler  # noqa: E402


class FakeApproval:
    def __init__(self, answer: bool):
        self.answer = answer
        self.requests = []

    def approve(self, request):
        self.requests.append(request)
        return self.answer


class OpenAIResponsesBackendTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "src").mkdir()
        self.store = RuntimeStore(self.root / "runtime.sqlite3")
        self.usage_db = self.root / "usage.sqlite3"
        self.profile = {
            "profile_version": 2,
            "project_id": "openai-adapter-test",
            "risk_tier": "routine",
            "data_classification": "internal",
            "approval_required": ["external_data_disclosure"],
            "optional_task_limits": {
                "max_calls": None,
                "max_input_tokens": None,
                "max_output_tokens": None,
                "max_elapsed_seconds": None,
            },
            "cost_reporting": "on_demand",
            "required_roles_by_risk": {"routine": ["Vishnu"], "elevated": ["Vishnu"], "critical": ["Vishnu"]},
        }
        self.task = {
            "task_id": "task-openai-1",
            "objective": "Inspect assigned source and summarize result",
            "risk_tier": "routine",
            "data_classification": "internal",
            "assignment_role": "Vishnu",
            "model_profile": "coding",
            "allowed_paths": ["src"],
            "allowed_operations": ["inspect"],
            "allowed_check_ids": [],
            "acceptance_criteria": [{"criterion_id": "AC-1", "description": "Read and report"}],
            "dependencies": [],
            "constraints": [],
            "repository_context": [],
        }

    def test_constructor_enforces_https_allowlist_and_valid_options(self):
        for bad_url in (
            "http://api.openai.com/v1/responses",
            "https://127.0.0.1/v1/responses",
            "https://evil.example.com/v1/responses",
            "https://user:pass@api.openai.com/v1/responses",
            "https://api.openai.com/v1/responses?debug=1",
        ):
            with self.assertRaises(ValueError):
                OpenAIResponsesBackend("gpt-5-2026-01-01", base_url=bad_url)

        with self.assertRaises(ValueError):
            OpenAIResponsesBackend("gpt-5-2026-01-01", base_url="https://api.openai.com:8443/v1/responses")
        with self.assertRaises(ValueError):
            OpenAIResponsesBackend("gpt-5-2026-01-01", max_output_tokens=15)

    def test_prepare_request_is_canonical_secret_free_and_enforces_limits(self):
        backend = OpenAIResponsesBackend(
            "gpt-5-2026-01-01",
            max_output_tokens=500,
            timeout_seconds=30.0,
            api_key_loader=lambda _: "sk-secret-do-not-leak",
            transport=lambda u, h, b, t: (200, {}, b"{}"),
        )
        registry = ToolRegistry()
        registry.register(ToolSpec(
            "read_source", "Read source file", "inspect",
            lambda args, action_id: {"ok": True},
            {"path": "string"}, frozenset({"path"}),
            path_argument="path", allowed_roles=frozenset({"Vishnu"}),
        ))
        prepared = backend.prepare_request(
            "Vishnu", self.task, [], registry.for_role("Vishnu"), "req-1",
            {"max_output_tokens": 120, "max_elapsed_seconds": 12},
        )
        self.assertTrue(AgentRuntime._valid_prepared_request(prepared, "req-1", backend))
        self.assertNotIn("sk-secret-do-not-leak", prepared.payload_json)
        body = json.loads(prepared.payload_json)
        self.assertEqual(body["model"], "gpt-5-2026-01-01")
        self.assertFalse(body["store"])
        self.assertFalse(body["parallel_tool_calls"])
        self.assertEqual(body["max_output_tokens"], 120)
        self.assertEqual(body["text"], {"format": {"type": "json_object"}})
        self.assertEqual(body["tools"][0]["name"], "read_source")

        default_backend = OpenAIResponsesBackend(
            "gpt-5-2026-01-01", api_key_loader=lambda _: "sk-test",
            transport=lambda u, h, b, t: (200, {}, b"{}"),
        )
        default_request = default_backend.prepare_request("Vishnu", self.task, [], [], "req-default", {})
        self.assertEqual(json.loads(default_request.payload_json)["max_output_tokens"], 2048)

        with self.assertRaises(OpenAIBackendError):
            backend.prepare_request("Vishnu", self.task, [], [], "req-2", {"max_output_tokens": 15})
        with self.assertRaises(OpenAIBackendError):
            backend.prepare_request("Vishnu", self.task, [], [], "req-3", {"max_elapsed_seconds": 0})

    def test_end_to_end_runtime_tool_call_disclosure_approval_and_metering(self):
        sent_requests = []
        valid_result = {
            "task_id": "task-openai-1",
            "agent": "Vishnu",
            "status": "COMPLETE",
            "findings": ["Read src/app.py"],
            "evidence": [{"evidence_id": "ev-1", "claim": "Read file", "source": "tool",
                          "location": "src/app.py", "verification": "direct"}],
            "criteria": [{"criterion_id": "AC-1", "status": "pass", "evidence_ids": ["ev-1"]}],
            "assumptions": [], "uncertainty": [], "risks": [],
        }
        responses = iter([
            {
                "id": "resp_1",
                "status": "completed",
                "model": "gpt-5-2026-01-01",
                "output": [{"type": "function_call", "name": "read_source", "call_id": "fc_1",
                            "arguments": json.dumps({"path": "src/app.py"})}],
                "usage": {"input_tokens": 50, "input_tokens_details": {"cached_tokens": 10}, "output_tokens": 20},
            },
            {
                "id": "resp_2",
                "status": "completed",
                "model": "gpt-5-2026-01-01",
                "output": [{"type": "message", "content": [{"type": "output_text", "text": json.dumps(valid_result)}]}],
                "usage": {"input_tokens": 80, "input_tokens_details": {"cached_tokens": 20}, "output_tokens": 30},
            },
        ])

        def fake_transport(url, headers, body_bytes, timeout_seconds):
            sent_requests.append((url, headers, body_bytes, timeout_seconds))
            return 200, {}, json.dumps(next(responses)).encode("utf-8")

        backend = OpenAIResponsesBackend(
            "gpt-5-2026-01-01",
            timeout_seconds=45.0,
            api_key_loader=lambda _: "sk-test-token",
            transport=fake_transport,
        )
        registry = ToolRegistry()
        registry.register(ToolSpec(
            "read_source", "Read source file", "inspect",
            lambda args, action_id: {"path": args["path"], "content": "print('hi')"},
            {"path": "string"}, frozenset({"path"}),
            path_argument="path", allowed_roles=frozenset({"Vishnu"}),
        ))
        approval = FakeApproval(True)
        task = dict(self.task, execution_limits={"max_output_tokens": 200, "max_elapsed_seconds": 15})
        outcome = AgentRuntime(self.root, self.store, registry, self.profile, self.usage_db, approval).run(task, backend)

        self.assertEqual(outcome.status, "complete")
        self.assertEqual(outcome.model_turns, 2)
        self.assertEqual(outcome.tool_calls, 1)
        self.assertEqual(outcome.usage_capture_errors, 0)
        self.assertEqual(len(approval.requests), 2)
        self.assertEqual(sent_requests[0][2].decode("utf-8"), approval.requests[0].arguments["payload_json"])
        self.assertEqual(sent_requests[0][1]["Authorization"], "Bearer sk-test-token")
        self.assertLessEqual(sent_requests[0][3], 15.0)

        db = sqlite3.connect(self.usage_db)
        try:
            rows = db.execute(
                "SELECT action_type, usage_status, input_tokens, cached_input_tokens, output_tokens FROM usage_events ORDER BY sequence"
            ).fetchall()
        finally:
            db.close()
        self.assertEqual(rows, [
            ("model", "complete", 50, 10, 20),
            ("tool", "not_applicable", None, None, None),
            ("model", "complete", 80, 20, 30),
        ])

    def test_snapshot_mismatch_missing_key_http_errors_and_redaction(self):
        self.profile["approval_required"] = []
        # Missing API key fails closed before calling transport.
        transport_called = []
        no_key_backend = OpenAIResponsesBackend(
            "gpt-5-2026-01-01",
            api_key_loader=lambda _: None,
            transport=lambda u, h, b, t: transport_called.append(True) or (200, {}, b"{}"),
        )
        outcome_no_key = AgentRuntime(self.root, self.store, ToolRegistry(), self.profile, self.usage_db).run(
            self.task, no_key_backend)
        self.assertEqual(outcome_no_key.status, "failed")
        self.assertEqual(transport_called, [])

        # Exception messages never leak secrets or prompts.
        prepared = no_key_backend.prepare_request("Vishnu", self.task, [], [], "req-secret", {})
        with self.assertRaises(OpenAIBackendError) as ctx:
            no_key_backend.invoke(prepared)
        self.assertNotIn("Inspect assigned source", str(ctx.exception))

        # Model alias/snapshot mismatch is blocked by AgentRuntime.
        alias_backend = OpenAIResponsesBackend(
            "gpt-5",
            api_key_loader=lambda _: "sk-test",
            transport=lambda u, h, b, t: (200, {}, json.dumps({
                "status": "completed",
                "model": "gpt-5-2026-01-01",
                "output": [{"type": "message", "content": [{"type": "output_text", "text": "{}"}]}],
                "usage": {"input_tokens": 5, "input_tokens_details": {"cached_tokens": 0}, "output_tokens": 5},
            }).encode("utf-8")),
        )
        outcome_alias = AgentRuntime(self.root, self.store, ToolRegistry(), self.profile, self.usage_db).run(
            self.task, alias_backend)
        self.assertEqual(outcome_alias.status, "blocked")
        self.assertIn("unapproved model identity", outcome_alias.errors[0])

    def test_incomplete_refusal_partial_usage_and_multi_tool_fail_closed_while_metering(self):
        self.profile["approval_required"] = []
        for idx, (payload, expected_status, expected_row) in enumerate((
            ({"status": "incomplete", "model": "gpt-5-2026-01-01", "output": [],
              "incomplete_details": {"reason": "max_output_tokens"},
              "usage": {"input_tokens": 12, "output_tokens": 16}}, "turn_limit", ("partial", 12, None, 16)),
            ({"status": "completed", "model": "gpt-5-2026-01-01",
              "output": [{"type": "message", "content": [{"type": "refusal", "refusal": "cannot comply"}]}],
              "usage": {"input_tokens": 7, "input_tokens_details": {"cached_tokens": 0}, "output_tokens": 2}},
             "blocked", ("complete", 7, 0, 2)),
            ({"status": "completed", "model": "gpt-5-2026-01-01",
              "output": [{"type": "function_call", "name": "a", "call_id": "1", "arguments": "{}"},
                         {"type": "function_call", "name": "b", "call_id": "2", "arguments": "{}"}],
              "usage": {"input_tokens": 9, "input_tokens_details": {"cached_tokens": 0}, "output_tokens": 4}},
             "blocked", ("complete", 9, 0, 4)),
            ({"status": "completed",
              "output": [{"type": "message", "content": [{"type": "output_text", "text": "{}"}]}],
              "usage": {"input_tokens": 6, "input_tokens_details": {"cached_tokens": 0}, "output_tokens": 1}},
             "blocked", ("complete", 6, 0, 1)),
        )):
            backend = OpenAIResponsesBackend(
                "gpt-5-2026-01-01",
                api_key_loader=lambda _: "sk-test",
                transport=lambda u, h, b, t, p=payload: (200, {}, json.dumps(p).encode("utf-8")),
            )
            outcome = AgentRuntime(self.root, self.store, ToolRegistry(), self.profile, self.usage_db).run(
                self.task, backend)
            self.assertEqual(outcome.status, expected_status, f"case {idx}")
            self.assertEqual(outcome.model_turns, 1)
            db = sqlite3.connect(self.usage_db)
            try:
                row = db.execute(
                    "SELECT usage_status, input_tokens, cached_input_tokens, output_tokens FROM usage_events ORDER BY sequence DESC LIMIT 1"
                ).fetchone()
            finally:
                db.close()
            self.assertEqual(row, expected_row)

        # Partial usage (missing cached_tokens) is not fabricated as 0.
        partial_backend = OpenAIResponsesBackend(
            "gpt-5-2026-01-01",
            api_key_loader=lambda _: "sk-test",
            transport=lambda u, h, b, t: (200, {}, json.dumps({
                "status": "completed",
                "model": "gpt-5-2026-01-01",
                "output": [{"type": "message", "content": [{"type": "output_text", "text": json.dumps({
                    "task_id": "task-openai-1", "agent": "Vishnu", "status": "BLOCKED", "findings": [],
                    "evidence": [], "criteria": [{"criterion_id": "AC-1", "status": "not_checked", "evidence_ids": []}],
                    "assumptions": [], "uncertainty": [], "risks": [],
                })}]}],
                "usage": {"input_tokens": 11, "output_tokens": 4},
            }).encode("utf-8")),
        )
        outcome_partial = AgentRuntime(self.root, self.store, ToolRegistry(), self.profile, self.usage_db).run(
            self.task, partial_backend)
        self.assertEqual(outcome_partial.status, "blocked")
        db = sqlite3.connect(self.usage_db)
        try:
            last_row = db.execute(
                "SELECT usage_status, input_tokens, cached_input_tokens, output_tokens FROM usage_events ORDER BY sequence DESC LIMIT 1"
            ).fetchone()
        finally:
            db.close()
        self.assertEqual(last_row, ("partial", 11, None, 4))

    def test_invoke_rejects_tampered_noncanonical_prepared_request(self):
        backend = OpenAIResponsesBackend(
            "gpt-5-2026-01-01",
            api_key_loader=lambda _: "sk-test",
            transport=lambda u, h, b, t: (200, {}, b"{}"),
        )
        tampered = PreparedModelRequest("req-1", "openai", "gpt-5-2026-01-01", '{"b": 1, "a": 2}')
        with self.assertRaises(OpenAIBackendError):
            backend.invoke(tampered)
        self.assertEqual(canonical_json({"b": 1, "a": 2}), '{"a":2,"b":1}')

        # HTTP 429 / 5xx errors return sanitized status codes without echoing headers or bodies.
        err_backend = OpenAIResponsesBackend(
            "gpt-5-2026-01-01",
            api_key_loader=lambda _: "sk-do-not-echo",
            transport=lambda u, h, b, t: (429, {}, b'{"error":{"message":"sk-do-not-echo"}}'),
        )
        prepared_ok = err_backend.prepare_request("Vishnu", self.task, [], [], "req-429", {})
        with self.assertRaises(OpenAIBackendError) as err_ctx:
            err_backend.invoke(prepared_ok)
        self.assertEqual(str(err_ctx.exception), "OpenAI API HTTP 429")
        self.assertNotIn("sk-do-not-echo", str(err_ctx.exception))

        # Redirects are blocked to prevent Authorization header exfiltration.
        with self.assertRaises(OpenAIBackendError):
            _NoRedirectHandler().redirect_request(None, None, 307, "Redirect", {}, "https://evil.example.com")

    def test_hardening_bounds_header_sanitization_and_default_transport(self):
        from openai_backend import MAX_OPENAI_RESPONSE_BYTES, _default_transport
        import urllib.error
        import urllib.request

        # Control characters in API key or request_id fail closed without leaking the key.
        crlf_backend = OpenAIResponsesBackend(
            "gpt-5-2026-01-01",
            api_key_loader=lambda _: "sk-secret\r\nX-Injected: bad",
            transport=lambda u, h, b, t: (200, {}, b"{}"),
        )
        prepared = crlf_backend.prepare_request("Vishnu", self.task, [], [], "req-crlf", {})
        with self.assertRaises(OpenAIBackendError) as key_ctx:
            crlf_backend.invoke(prepared)
        self.assertNotIn("sk-secret", str(key_ctx.exception))

        # Oversized HTTP 200 response from transport is rejected before json.loads.
        oversized_backend = OpenAIResponsesBackend(
            "gpt-5-2026-01-01",
            api_key_loader=lambda _: "sk-test",
            transport=lambda u, h, b, t: (200, {}, b"x" * (MAX_OPENAI_RESPONSE_BYTES + 1)),
        )
        prepared_big = oversized_backend.prepare_request("Vishnu", self.task, [], [], "req-big", {})
        with self.assertRaises(OpenAIBackendError):
            oversized_backend.invoke(prepared_big)

        # _default_transport installs ProxyHandler({}), enforces size limit, and sanitizes HTTPError/TimeoutError.
        class FakeResponse:
            def __init__(self, body):
                self.status = 200
                self.headers = {"Content-Type": "application/json"}
                self._body = body
            def read(self, n=-1):
                return self._body[:n] if n >= 0 else self._body
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False

        class FakeOpener:
            def __init__(self, behavior):
                self.behavior = behavior
            def open(self, req, timeout=None):
                if callable(self.behavior):
                    return self.behavior(req, timeout)
                raise self.behavior

        with patch("urllib.request.build_opener") as mock_builder:
            mock_builder.return_value = FakeOpener(lambda req, t: FakeResponse(b'{"ok":true}'))
            status, _, body = _default_transport("https://api.openai.com/v1/responses", {"Authorization": "Bearer sk"}, b"{}", 10.0)
            self.assertEqual((status, body), (200, b'{"ok":true}'))
            handlers = mock_builder.call_args[0]
            self.assertTrue(any(isinstance(h, urllib.request.ProxyHandler) and h.proxies == {} for h in handlers))

            mock_builder.return_value = FakeOpener(lambda req, t: FakeResponse(b"y" * (MAX_OPENAI_RESPONSE_BYTES + 1)))
            with self.assertRaises(OpenAIBackendError):
                _default_transport("https://api.openai.com/v1/responses", {}, b"{}", 10.0)

            mock_builder.return_value = FakeOpener(urllib.error.HTTPError("https://api.openai.com/v1/responses", 502, "Bad Gateway", {}, None))
            with self.assertRaises(OpenAIBackendError) as http_ctx:
                _default_transport("https://api.openai.com/v1/responses", {}, b"{}", 10.0)
            self.assertEqual(str(http_ctx.exception), "OpenAI API HTTP 502")

            mock_builder.return_value = FakeOpener(TimeoutError("raw socket detail"))
            with self.assertRaises(OpenAIBackendError) as to_ctx:
                _default_transport("https://api.openai.com/v1/responses", {}, b"{}", 10.0)
            self.assertEqual(str(to_ctx.exception), "OpenAI API request timed out")


if __name__ == "__main__":
    unittest.main()
