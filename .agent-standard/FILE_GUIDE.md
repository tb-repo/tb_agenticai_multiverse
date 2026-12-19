# Workspace File Guide

This guide summarizes the files in this workspace, what each one is for, and when it is used. The workspace is primarily a portable agent policy/runtime package rather than a project application containing product source code.

## Entry points and core guidance

| File | Purpose | When it is used |
|---|---|---|
| [`AGENTS.md`](../AGENTS.md) | Workspace instruction entry point; directs agents to the portable standard and sets operating rules. | At the start of work in this workspace. |
| [`.agent-standard/AGENT_STANDARD.md`](AGENT_STANDARD.md) | Canonical agent policy for security, evidence, roles, and workflow. | Before an agent takes on a role or task. |
| [`.agent-standard/AGENT_ROSTER.md`](AGENT_ROSTER.md) | Defines roles such as Brahma, Saraswati, Vishvakarma, Vishnu, Shiva, and Parvati, including their boundaries. | When assigning work and checking role responsibilities. |
| [`.agent-standard/AGENT_RUNTIME_CONTRACT.md`](AGENT_RUNTIME_CONTRACT.md) | Defines task/result expectations, approval rules, and runtime obligations. | Before activating a role or integrating its result. |
| [`.agent-standard/RUNTIME_ARCHITECTURE.md`](RUNTIME_ARCHITECTURE.md) | Describes runtime design, trust boundaries, recovery behavior, and host-integration gaps. | When assessing the runtime or planning host integration. |
| [`.agent-standard/AGENT_FLOW.md`](AGENT_FLOW.md) | Mermaid diagram showing the actual runtime loop, role labels, and host-dependent integration points. | When you want a visual overview of how a task moves through the setup. |
| [`.agent-standard/README.md`](README.md) | Setup guide, commands, migration notes, and current integration status. | When adopting or maintaining the package. |
| [`.agent-standard/CHANGELOG.md`](CHANGELOG.md) | Records package and standard changes by version. | When reviewing changes between updates. |
| [`.agent-standard/STANDARDS.md`](STANDARDS.md) | Tracks external standards and references that inform the policy. | During policy review and periodic updates. |
| [`.agent-standard/MODEL_SELECTION.md`](MODEL_SELECTION.md) | Describes model capability profiles and model-selection guidance. | When choosing or mapping models to roles. |
| [`.agent-standard/PROVIDER_ADAPTERS.md`](PROVIDER_ADAPTERS.md) | Explains host/provider integration steps and known limitations. | When configuring Codex, Antigravity, or another host. |
| [`.agent-standard/ADAPTER_CONFORMANCE.md`](ADAPTER_CONFORMANCE.md) | Tracks adapter coverage, verification status, and known gaps. | When evaluating whether to rely on a host integration. |

## Runtime, validation, and policy

| File | Purpose | When it is used |
|---|---|---|
| [`.agent-standard/agent_runtime.py`](agent_runtime.py) | Portable runtime kernel for profile validation, task execution, tool brokering, approvals, and workflows. | When running the bundled runtime or integrating it into a host. |
| [`.agent-standard/contract_validation.py`](contract_validation.py) | Checks project profiles, task capsules, and agent results for required invariants. | Before accepting profiles, tasks, or agent results. |
| [`.agent-standard/policy_gate.py`](policy_gate.py) | Evaluates whether a proposed operation fits a task capsule's permissions; it does not intercept actions by itself. | When a host adapter checks an action before performing it. |
| [`.agent-standard/check_standard.py`](check_standard.py) | Checks package structure and selected standard-maintenance requirements. | After changing the standard or supporting files. |
| [`.agent-standard/.gitignore`](.gitignore) | Excludes local state, such as ledgers and local configuration, from version control. | Whenever Git evaluates files under `.agent-standard`. |

## Task, result, and project contracts

| File | Purpose | When it is used |
|---|---|---|
| [`.agent-standard/task-capsule.schema.json`](task-capsule.schema.json) | Machine-readable format for bounded task assignments. | When a host validates a task assignment. |
| [`.agent-standard/task-capsule.example.json`](task-capsule.example.json) | Example task assignment. | As a reference when creating a task capsule. |
| [`.agent-standard/agent-result.schema.json`](agent-result.schema.json) | Machine-readable format for agent results and evidence. | When validating an agent result. |
| [`.agent-standard/project-profile.schema.json`](project-profile.schema.json) | Defines project role requirements, risk/data baselines, limits, and approval settings. | When validating a project's runtime configuration. |
| [`.agent-standard/project-profile.example.json`](project-profile.example.json) | Starter project profile. | When configuring a project that adopts this package. |

## Host adapters and hook configuration

| File | Purpose | When it is used |
|---|---|---|
| [`.codex/hooks.json`](../.codex/hooks.json) | Local Codex hook configuration. | When Codex loads the workspace hooks, subject to host review/trust. |
| [`.codex/hooks.example.json`](../.codex/hooks.example.json) | Example Codex hook configuration. | When adapting the package to another Codex workspace. |
| [`.agents/hooks.example.json`](../.agents/hooks.example.json) | Example Antigravity hook configuration. | When setting up the optional Antigravity integration. |
| [`.agent-standard/codex_adapter.py`](codex_adapter.py) | Maps supported Codex hook events into usage-meter events. | When configured Codex hooks report model or tool activity. |
| [`.agent-standard/codex-adapter.json`](codex-adapter.json) | Local Codex adapter mapping, such as project/provider identifiers. | When the Codex adapter runs; keep it local to this workspace. |
| [`.agent-standard/codex-adapter.example.json`](codex-adapter.example.json) | Example Codex adapter mapping. | When configuring a different workspace. |
| [`.agent-standard/antigravity_adapter.py`](antigravity_adapter.py) | Maps supported Antigravity hook events into usage-meter events. | If Antigravity hooks are configured. |
| [`.agent-standard/antigravity-adapter.example.json`](antigravity-adapter.example.json) | Example Antigravity adapter configuration. | When setting up that optional adapter. |
| [`.agent-standard/openai_backend.py`](openai_backend.py) | Optional stdlib `ModelBackend` for OpenAI `/v1/responses` (separate from Codex hooks). | When running `AgentRuntime` against the OpenAI API with owner credentials. |

## Usage and cost analysis

| File | Purpose | When it is used |
|---|---|---|
| [`.agent-standard/USAGE_METERING.md`](USAGE_METERING.md) | Documents event capture, accuracy limits, pricing metadata, and on-demand reporting. | When configuring or interpreting usage/cost reports. |
| [`.agent-standard/usage_meter.py`](usage_meter.py) | Records and reports model/tool usage events in a local ledger. | When an adapter records activity or a meter command is run. |
| [`.agent-standard/usage-event.schema.json`](usage-event.schema.json) | Defines the structure of a usage event. | When validating events written by an adapter. |
| [`.agent-standard/pricing.json`](pricing.json) | Local model pricing metadata. | When cost reports need verified rate data. |
| [`.agent-standard/pricing.schema.json`](pricing.schema.json) | Defines the pricing metadata format. | When validating pricing records. |
| [`.agent-standard/spend_report.py`](spend_report.py) | Produces deterministic spend reports from the ledger without an AI call. | Whenever usage/spend analysis is requested. |
| [`.agent-standard/budgets.schema.json`](budgets.schema.json) | Defines optional budget-analysis/reporting settings. | When validating threshold configuration. |
| [`.agent-standard/budgets.example.json`](budgets.example.json) | Example budget/reporting configuration. | As a starting point for optional on-demand alerts. |
| [`.agent-standard/budget_check.py`](budget_check.py) | Compares recorded spend with configured thresholds and reports coverage; it does not gate agent runs. | When a budget or spend check is explicitly requested. |

## Examples and tests

| File | Purpose | When it is used |
|---|---|---|
| [`.agent-standard/examples/offline_demo.py`](examples/offline_demo.py) | Demonstrates runtime flow with synthetic data and no provider credentials. | For a local demonstration of the generic runtime. |
| [`.agent-standard/tests/test_agent_runtime.py`](tests/test_agent_runtime.py) | Tests runtime behavior, profiles, workflow limits, and approvals. | When checking runtime changes. |
| [`.agent-standard/tests/test_contract_validation.py`](tests/test_contract_validation.py) | Tests task, result, and profile validation. | When checking contract-validation changes. |
| [`.agent-standard/tests/test_policy_gate.py`](tests/test_policy_gate.py) | Tests policy-gate decisions. | When checking policy rules. |
| [`.agent-standard/tests/test_usage_meter.py`](tests/test_usage_meter.py) | Tests usage recording and reporting. | When checking the usage meter. |
| [`.agent-standard/tests/test_budget_check.py`](tests/test_budget_check.py) | Tests budget-analysis behavior. | When checking reporting thresholds. |
| [`.agent-standard/tests/test_codex_adapter.py`](tests/test_codex_adapter.py) | Tests Codex event mapping. | When checking Codex adapter changes. |
| [`.agent-standard/tests/test_antigravity_adapter.py`](tests/test_antigravity_adapter.py) | Tests Antigravity event mapping. | When checking Antigravity adapter changes. |
| [`.agent-standard/tests/test_openai_backend.py`](tests/test_openai_backend.py) | Tests `OpenAIResponsesBackend` with mocked HTTP transport (no live calls). | When checking OpenAI API `ModelBackend` changes. |

## Typical starting points

- **Starting work:** read `AGENTS.md`, then the standard, roster, and runtime contract relevant to the task.
- **Integrating a project or host:** start with `README.md`, `PROVIDER_ADAPTERS.md`, the project profile schema/example, and `RUNTIME_ARCHITECTURE.md`.
- **Reviewing usage or cost:** consult `USAGE_METERING.md`, then run `spend_report.py` or `budget_check.py` when requested. These tools do not make AI calls and do not restrict routine runs.
- **Maintaining the package:** run the relevant tests and `check_standard.py` after changes.

## Important integration limit

Hook and adapter files can only record events exposed by their host. Their presence alone does not prove complete usage capture or enforce host permissions. Host-side permissions, approvals, sandboxing, provider integration, and conformance still need to be implemented and verified for the environment where the agents will run.
