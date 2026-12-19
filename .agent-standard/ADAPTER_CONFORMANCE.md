# Host Adapter Conformance Record

Record observed behavior for each host before claiming complete metering or enforcement. This is a workspace template and must be updated from real host runs.

## OpenAI API (`OpenAIResponsesBackend`)

- **Configuration:** Optional `ModelBackend` implementation in [openai_backend.py](openai_backend.py) targeting `https://api.openai.com/v1/responses` via Python stdlib `urllib.request` (separate from Codex IDE/CLI lifecycle hooks and Codex subscriptions).
- **Controls implemented:** Enforces HTTPS host allowlisting (`443`/default port only, disables proxies and HTTP redirects, TLS >= 1.2), validates header inputs, reads `OPENAI_API_KEY` only inside `invoke()`, sends `PreparedModelRequest.payload_json` bytes verbatim (`store=false`, `parallel_tool_calls=false`), applies a configurable per-response `max_output_tokens` cap (default 2,048), enforces response/tool-argument/result byte bounds, fails closed when `"model"` is missing or differs from the configured `model_id`, and keeps missing usage counts as `None`.
- **Input-limit caveat:** The adapter cannot put `max_input_tokens` on a Responses API request. The runtime checks returned input usage after the call and stops subsequent turns when the task limit is exceeded; one in-flight request may exceed the remaining input allowance.
- **Verification:** Offline unit tests (`tests/test_openai_backend.py`) use mocked HTTP transport only; **no live OpenAI API calls have been executed**.
- **Live conformance:** Pending human owner API credentials, verified OpenAI org retention/ZDR settings, pinned snapshot `model_id`s (and optional `pricing.json` entries), and explicit approval to incur API token charges.

## Codex

- **Configuration:** `.codex/hooks.json` is present; `.agent-standard/codex-adapter.json` uses a workspace-local project ID and provider mapping. Replace both mappings when adopting the package elsewhere.
- **Trust/activation:** Pending user review and trust in Codex. A configured hook file is not proof that hooks ran.
- **Model metering:** `PostModelRequest` is configured. The adapter accepts canonical `input_tokens`, `cached_input_tokens`, and `output_tokens` fields; absent or differently named values are recorded as unavailable. Verify the installed Codex payload before marking this complete.
- **Tool metering:** `PostToolUse` is configured and omits tool arguments/results from the ledger. Tool costs remain unknown unless later reconciled through a supported billing source.
- **Known gaps:** Codex documents hosted/specialized tool paths that can bypass local hooks. Hook coverage is therefore not assumed complete. The hook does not enforce task capsule paths, native sandbox settings, network restrictions, or human approval.
- **Live conformance:** Not yet observed. After trust, make one controlled test model request and one read-only tool call; compare hook counts with the response ledger, inspect only IDs/metadata/tokens, then record host version, model field mapping, and observed coverage here.

## Google Antigravity

- **Configuration:** Optional hook template is `.agents/hooks.example.json`; adapter config example is `.agent-standard/antigravity-adapter.example.json`.
- **Activation:** Not installed or trusted in the host.
- **Model metering:** Current documented `PostInvocation` payload does not expose per-call token or billed-cost fields. The adapter records unavailable usage; it cannot calculate accurate model cost from this hook alone.
- **Tool metering:** `PostToolUse` records tool identity only; tool cost is unknown.
- **Known gaps:** No per-call token/cost coverage verification or task permission enforcement is claimed.
- **Live conformance:** Not yet observed. Reassess against the installed Antigravity version and official hook schema before activation.
