# Portable Agent Standard Package

This folder is the canonical policy, machine-readable contracts, maintenance check, and usage meter. The root [AGENTS.md](../AGENTS.md) is an instruction-file entry point. Provider/IDE instruction files alone do not enforce permissions or intercept usage.

## Adopt in another repository

1. Copy the root `AGENTS.md` and this entire folder to the target repository.
2. Use the [Codex hooks example](../.codex/hooks.example.json) or [Antigravity hooks example](../.agents/hooks.example.json) when targeting those hosts; hooks stay opt-in until their matching adapter config is supplied and trusted.
3. Implement the provider adapter obligations in [PROVIDER_ADAPTERS.md](PROVIDER_ADAPTERS.md): call [policy_gate.py](policy_gate.py) before each tool action, enforce network/approval controls in the host, validate schemas and business rules with [contract_validation.py](contract_validation.py), and emit an event per model/tool action. The policy-gate CLI is diagnostic only; it does not execute actions or intercept host tools.
4. Add verified, date-effective model prices to `pricing.json` or use provider-reported USD cost. No provider rates are prefilled; do not guess them.
5. Configure the target project from `project-profile.example.json`; validate it against `project-profile.schema.json`.
6. Copy `budgets.example.json` to a local `budgets.json` and set project-specific rolling windows, analysis thresholds, and cooldowns if useful. Run `budget_check.py` on demand with an authoritative expected action count for complete capture coverage. These thresholds are for reporting only; they do not gate agent runs.
7. Use `spend_report.py` whenever you want response, date-range, or all-time usage and spend details without an AI call. Keep incomplete coverage visible. When asked, agents can update verified pricing metadata in `pricing.json` so future reports can estimate cost.
8. Run `python .agent-standard/check_standard.py` after standard updates. It checks file structure, contract examples, and review age; when the optional `jsonschema` package is installed, it also validates schema-backed examples. It does not validate live provider integrations or actual host security enforcement.

## Reusable local checks

- Check a task before an action: `python .agent-standard/policy_gate.py --capsule .agent-standard/task.json --operation inspect --workspace . --path src/module.py`. The host must call the gate itself before performing the action; a standalone allow result is not an approval or sandbox.
- Keep repeated analysis deterministic: use `spend_report.py` and `budget_check.py` on demand rather than asking an agent to recalculate ledger totals. Update pricing metadata only from a verified provider source.
- Run the focused package suite with `python -m unittest discover -s .agent-standard/tests -v`, and run `python .agent-standard/check_standard.py` for offline structure and schema-file checks.

## Contract version 2 migration

Project profiles now use `profile_version: 2` and `cost_reporting: "on_demand"`; remove `unknown_cost_policy` and `max_cost_usd`. Task capsules use `execution_limits` for optional call/token/time limits; remove the old `budget` property and its cost cap. Agent result `checks_run` entries identify the allowlisted `check_id` and may reference `evidence_ids`; they no longer carry free-form command text. Spend analysis remains in `budgets.json` and is not an execution control.

## Current integration state

The repository includes a provider-neutral local runtime kernel in [agent_runtime.py](agent_runtime.py), project-profile enforcement, a synthetic [offline demonstration](examples/offline_demo.py), and the runtime's [trust boundaries and integration gaps](RUNTIME_ARCHITECTURE.md). It enforces project risk/data baselines, cumulative workflow limit caps, risk-tier role coverage, active-run tool binding, profile-mapped backend selection, isolated high-risk reviewer contexts, the critical Shiva verification profile and distinct builder/verifier model identities, destructive-write approval, and configured approval of the exact prepared model request. Role plans are caller supplied and execute serially; this remains a reusable foundation, not a production-ready orchestrator. Real provider and tool adapters, a secure human approval channel, OS isolation, secrets handling, and other host actions must be implemented and verified for the selected project.

Codex hooks are configured locally but require user review/trust before execution. The project/provider mapping is local and ignored by version control. The Antigravity adapter remains an opt-in template. Codex can provide token counts on supported model hook events when its payload includes recognized fields; Antigravity's documented model hook currently lacks per-call token/cost details. Neither metering adapter enforces task permissions. Until host coverage and policy enforcement are separately verified, the ledger must not be described as complete and the standard must not claim the native host has been gated.

See [usage metering](USAGE_METERING.md), [agent workflow](AGENT_ROSTER.md), [runtime contract](AGENT_RUNTIME_CONTRACT.md), and [standards register](STANDARDS.md).

See the [adapter conformance record](ADAPTER_CONFORMANCE.md) for the current Codex and Antigravity hook status and known limits.
