# Portable Agentic AI Engineering Standard

A provider-neutral governance standard, contract schema suite, local runtime kernel, and on-demand usage/cost meter for building software safely with AI agents across IDEs and model providers.

> **Current state:** The portable policy, schemas, local runtime kernel, 2-round Design Council, 5W2H decision brief validation, usage meter, and offline test suite are implemented and verified with synthetic/mocked backends. Live provider conformance (OpenAI API, Codex hooks, Google Antigravity hooks), authenticated human approval UIs, OS sandboxing, and project-specific tool handlers remain host integration work.

---

## Repository Layout

| Path | Purpose |
|---|---|
| [`AGENTS.md`](AGENTS.md) | Root agent instruction entry point pointing to the canonical standard. |
| [`.agent-standard/`](.agent-standard/README.md) | Canonical policy (`v1.12.0`), JSON Schemas, runtime kernel, metering tools, adapters, demo, and tests. |
| [`.agent-standard/FILE_GUIDE.md`](.agent-standard/FILE_GUIDE.md) | Complete index of every file in `.agent-standard/` and when to use it. |
| [`.codex/`](.codex/hooks.example.json) | Codex lifecycle hook configs (`hooks.example.json` template and workspace `hooks.json` for metering). |
| [`.agents/hooks.example.json`](.agents/hooks.example.json) | Opt-in Google Antigravity hook template for usage metering. |

---

## Key Capabilities

- **Bounded Roles & Separation of Duties ([`AGENT_ROSTER.md`](.agent-standard/AGENT_ROSTER.md)):** Defines six roles—`Brahma` (orchestrator), `Saraswati` (requirements), `Vishvakarma` (architecture), `Vishnu` (builder), `Shiva` (independent verifier), and `Parvati` (security/governance)—while keeping routine work single-role (`Vishnu`) by default.
- **2-Round Read-Only Design Council & 5W2H Human Gates ([`agent_runtime.py`](.agent-standard/agent_runtime.py)):** For `elevated`, `critical`, or explicit `material_tradeoff` work, `WorkflowOrchestrator.run_council` / `run_with_council` runs independent Round 1 specialist positions followed by Round 2 peer critique (`council_position`), enforcing journal-bound **5W2H Decision Briefs** (`Who`, `What`, `When`, `Where`, `Why`, `How`, optional `How much`, plus `decision_requested`, `options`, and `evidence_refs`) before implementation can proceed.
- **Local Runtime Kernel & Brokered Tools ([`RUNTIME_ARCHITECTURE.md`](.agent-standard/RUNTIME_ARCHITECTURE.md)):** Validates project profiles and task capsules, clamps task limits to project baselines, shares cumulative execution budgets across council and build phases, isolates elevated/critical reviewers from builder self-reviews, enforces distinct provider/model identities for critical verification, and checks every tool call through `ToolBroker` and `policy_gate.py`.
- **On-Demand Usage & Spend Reporting ([`USAGE_METERING.md`](.agent-standard/USAGE_METERING.md)):** Immutable, SHA-256 hash-chained SQLite ledger (`usage_meter.py`), deterministic reports (`spend_report.py`), and rolling-window budget alerts (`budget_check.py`). Spend thresholds report coverage and cost honestly (distinguishing provider-reported USD, rate-card estimates, and `unknown` costs) and do not gate routine runs.
- **Optional Provider & IDE Adapters ([`PROVIDER_ADAPTERS.md`](.agent-standard/PROVIDER_ADAPTERS.md)):**
  - `openai_backend.py` (`OpenAIResponsesBackend`): Dependency-free Python stdlib adapter for OpenAI `/v1/responses` (2,048-token default output cap, `store=false`, HTTPS allowlist, redirects/proxies disabled; tested offline with mocked transport).
  - `codex_adapter.py` & `antigravity_adapter.py`: Opt-in lifecycle hook adapters for post-hoc usage logging (separate from `OpenAIResponsesBackend`; live conformance tracked in [`ADAPTER_CONFORMANCE.md`](.agent-standard/ADAPTER_CONFORMANCE.md)).

---

## Quick Verification (Offline, Zero External Dependencies)

Requires Python 3. From the repository root:

```powershell
# Run the full unit test suite
python -m unittest discover -s .agent-standard/tests -v

# Check package structure, JSON examples, schemas, links, and review age
python .agent-standard/check_standard.py

# Run the synthetic end-to-end runtime demo
python .agent-standard/examples/offline_demo.py
```

---

## Adopting in Another Project

1. Copy [`AGENTS.md`](AGENTS.md) and `.agent-standard/` into your target repository (or install as a global IDE plugin/rule set pointing to the standard).
2. Copy [`.agent-standard/project-profile.example.json`](.agent-standard/project-profile.example.json) to `.agent-standard/project-profile.json` and customize `project_id`, `risk_tier`, `data_classification`, `approval_required`, and `required_roles_by_risk`.
3. Optionally configure verified model rates in [`.agent-standard/pricing.json`](.agent-standard/pricing.json) and rolling spend thresholds from [`.agent-standard/budgets.example.json`](.agent-standard/budgets.example.json).
4. See [`.agent-standard/README.md`](.agent-standard/README.md) and [`.agent-standard/PROVIDER_ADAPTERS.md`](.agent-standard/PROVIDER_ADAPTERS.md) for IDE-specific entry points (Codex, Google Antigravity, Claude Code, Copilot, Cursor).
