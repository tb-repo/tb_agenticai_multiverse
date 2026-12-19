# Provider and IDE Adapters

Keep one canonical policy in `AGENT_STANDARD.md`. Before invoking any role, load `AGENT_RUNTIME_CONTRACT.md` and the applicable section of `AGENT_ROSTER.md`. Provider-specific files should be short entry points that reference or copy the canonical policy, not competing standards.

| Host convention | Adapter location | Portable setup |
|---|---|---|
| Codex | `AGENTS.md`, `.codex/hooks.example.json` | Copy the hook example to `.codex/hooks.json`, copy/configure `.agent-standard/codex-adapter.example.json` as `.agent-standard/codex-adapter.json`, then review and trust the hooks in Codex. |
| Google Antigravity | `AGENTS.md`, `.agents/hooks.example.json` | Copy the hook example to `.agents/hooks.json`, configure `.agent-standard/antigravity-adapter.json` from its example, then inspect the active hooks in Antigravity. |
| Claude Code | `CLAUDE.md` | Add a short file that points to `AGENTS.md` and the canonical standard; keep any Claude-only tool notes separate. |
| GitHub Copilot | `.github/copilot-instructions.md` | Point to the canonical standard and include only host-specific instructions needed by Copilot. |
| Cursor | `.cursor/rules/agent-standard.mdc` | Configure an always-applied rule that points to the canonical standard; scope other rules to relevant paths. |
| Other IDE/provider | Host's repository instruction file | Include the canonical standard or a stable relative link. Map permissions, tools, and checks to host capabilities. |

## Installation

1. Copy `AGENTS.md` and `.agent-standard/` to the root of the target repository.
2. Add a host adapter only if the IDE does not read `AGENTS.md`. Keep the adapter brief and link to `.agent-standard/AGENT_STANDARD.md`.
3. If the host cannot follow links or discover nested files, copy the canonical text into its instruction file and record that it is generated from the canonical version.
4. Confirm in a small task that the host loads repository instructions, honors tool permissions, and can run the required checks. Provider support varies; no single file format is universal.
5. Keep provider-specific model names, tool syntax, and permission configuration out of the canonical policy. Document them in a clearly named local adapter.
6. Map the logical model profiles in [MODEL_SELECTION.md](MODEL_SELECTION.md) to current, approved model IDs and verified prices. Do not claim per-agent model choice unless the host supports and exposes that routing.

## Bundled host adapters and conformance limits

- **OpenAI API `ModelBackend` (optional):** `openai_backend.py` (`OpenAIResponsesBackend`) implements `ModelBackend` for `AgentRuntime` against `/v1/responses` using Python stdlib `urllib.request` (`store=false`, `parallel_tool_calls=false`, redirects disabled, exact configured `model_id`). It sets a configurable per-response output cap (default 2,048 tokens); input-token limits are checked after the response because the request endpoint has no input-token cap. It uses API-key billing (`OPENAI_API_KEY`) and stays separate from Codex IDE/CLI hooks (`codex_adapter.py`). Verified with mocked transport only; live API conformance requires explicit owner approval.
- **Codex usage hooks:** `.codex/hooks.example.json` records documented `PostModelRequest` and `PostToolUse` events through `codex_adapter.py`. The model hook records per-attempt token counts only when the payload exposes the meter's canonical `input_tokens`, `cached_input_tokens`, and `output_tokens` fields; otherwise it records usage as unavailable. Tool arguments and results are discarded. Codex documents that some hosted/specialized tools do not pass through local tool hooks, so this does not prove complete capture. Hooks are opt-in and must be reviewed/trusted by the user.
- **Google Antigravity usage hooks:** `.agents/hooks.example.json` records `PostInvocation` and `PostToolUse` events through `antigravity_adapter.py`. The documented `PostInvocation` payload does not include token or billed-cost fields, so model usage is deliberately recorded as unavailable. This adapter does not provide accurate model cost accounting until the host exposes per-call usage.
- **Policy enforcement:** These metering hooks do not enforce task capsule permissions, sandboxing, network restrictions, or human approvals. The reusable `policy_gate.py` remains a building block; each host needs a separately reviewed pre-tool policy mapping and native sandbox/approval configuration before claiming enforcement.
- **Current status:** The Codex workspace hook is configured locally, but Codex must review/trust it before execution; its project ID/provider mapping is local and should be changed when copying this package. Antigravity remains an opt-in template. Record host/version, trusted hook status, mapped provider/model fields, missed tool paths, and observed expected-action coverage in a conformance report before relying on usage or spend reports.

## Required host controls

Every adapter must demonstrate, for the selected IDE/provider:

- all model requests and tool actions, retries, and failures flow through a usage-event hook;
- provider token counts and exact model IDs are captured without storing prompts or completions;
- output schemas are validated before orchestration accepts results;
- role-specific tool, repository, and network permissions are enforced outside prompts;
- path checks are bound to safe host file handles or equivalent controls to prevent time-of-check/time-of-use races;
- shell/check execution uses host-defined allowlisted command IDs, never arbitrary model-supplied command strings;
- approval is bound to the task and exact external/destructive action by the host's trusted approval mechanism;
- token/cost coverage, known costs, and unknown-cost events are available when the user requests analysis; spend thresholds are a separate reporting component and do not gate runs;
- the adapter can provide an authoritative action count for each response/window so budget capture coverage is measured rather than inferred from recorded rows;
- explicit task execution limits, if configured, are enforced separately from spend-analysis thresholds; missing pricing is reported as unknown and does not block calls.

Maintain an adapter conformance record with host/version, date, which controls were verified, and known gaps. Recheck after provider changes. Do not claim full capture or enforcement from the presence of this package alone.

## Portability limits

Instruction files and the local usage meter do not intercept arbitrary IDE actions. Enforce access, approvals, network restrictions, secret handling, schema validation, and metering in the IDE/provider configuration or an adapter/runtime layer. Hosted conversation UIs that expose no per-call usage or event hook cannot provide complete automatic accounting; show the gap rather than claiming coverage.
