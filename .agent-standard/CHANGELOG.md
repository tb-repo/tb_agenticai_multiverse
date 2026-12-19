# Changelog

## 1.13.0 — 2026-12-19

- Added a configurable OpenAI Responses API output-token ceiling with a cost-conscious 2,048-token default; request limits may lower that cap. The runtime now classifies provider refusals, incomplete output-limit responses, malformed responses, and provider failures as distinct sanitized run outcomes.
- Documented that OpenAI input-token limits are verified from returned usage after a call; the Responses API request has no input-token cap, so an in-flight request can exceed the remaining input allowance before the runtime stops later calls.
- Added regression coverage for the default output cap and provider output-limit exhaustion. Offline transport tests and the package checker remain the pre-live verification path; no live API calls are part of these checks.

## 1.12.0 — 2026-12-19

- Added a bounded 2-round read-only Design Council workflow (`WorkflowOrchestrator.run_council`, `approve_council`, `run_with_council`, and `CouncilOutcome`) requiring at least two distinct roles, restricted to elevated/critical tasks or explicit `material_tradeoff=True`, capped at 6 steps with mandatory call/token limits.
- Added optional `council_position` contract validation (`proposed_option`, `agreement_status`, `rationale`, `unresolved_objections`, verified `evidence_ids`) in `agent-result.schema.json` and `contract_validation.py` so Round 2 can resolve Round 1 dissent and `COMPLETE` status never implies consensus.
- Bound `WorkflowOrchestrator.run` / `run_with_council` to journal-recorded `council_aligned` (and `approval` when gated) events matching the parent task, per-run `task_id`/`role`/`result` digests, `consensus_digest`, and 5W2H brief digest, and carried council call/token/time consumption into the shared parent execution budget.
- Added `usage_meter.report_for_responses`, `CouncilOutcome.usage_report` (attached on all terminal council outcomes, including blocked and approval-pending), and `WorkflowOrchestrator.task_usage_report` so `WorkflowOutcome.usage_report` aggregates council rounds and implementation runs into one task-level report.
- Added the grounded **5W2H Decision Brief** (`build_5w2h_brief` / `validate_5w2h_brief` with `decision_requested`, `options`, `tradeoffs`, `unresolved_risks`, and `evidence_refs`) owned by Brahma without adding a separate seventh agent.

## 1.11.0 — 2026-12-12

- Fixed path-scope validation for workflow plans and made not-yet-created directory scopes explicit with a trailing separator.
- Added model-profile backend selection, isolated Vishnu builder results from elevated/critical Shiva and Parvati review contexts, and corrected usage-event accounting for provider failures and partial token fields.
- Applied reviewer-context isolation to direct runtime calls as well as workflows; validated shipped examples against JSON Schemas when the optional `jsonschema` package is installed.
- Prevented indirect prior-result leakage to elevated/critical reviewers, required the critical Shiva verification profile and rejected workflows that route Vishnu and Shiva to the same provider/model identity; aligned remaining result schema constraints.
- Closed the single-backend bypass for critical Shiva: a profile-to-backend mapping is now required before such a run can start.
- Made routine example configuration single-role by default, corrected Windows hook interpreter commands, and removed the workspace-specific identifier from the local adapter mapping.
- Aligned task/result/profile schemas with contract validation and extended the standard checker to validate shipped profile/task examples and the file/flow guides.
- Corrected the flow graph to distinguish explicit role planning by the caller from runtime behavior.

## 1.10.0 — 2026-12-12

- Wired validated project profiles into the runtime: enforce risk/data baselines, stricter project/task execution limits, required workflow-role coverage, destructive-write approvals, and external model-disclosure approvals.
- Added a digest-bound approval helper for host actions and dependency-free project-profile validation.
- Added direct-run safeguards so profiles requiring multiple roles must use the workflow orchestrator.
- Made parent workflow limits cumulative, required at least one configured role for each risk tier, and bound external-disclosure approval to the prepared canonical provider request body.
- Bound broker tool execution to active profile-validated run contexts and require role coverage for every risk tier present in the workflow.
- Kept cost reporting on demand; project spend thresholds do not gate routine model usage.

## 1.9.0 — 2026-12-12

- Added a provider-neutral local runtime kernel with capsule validation, bounded serial orchestration, brokered allowlisted tools, exact-action approval hooks, replay safeguards, metadata-only run journaling, and configured usage capture that never gates execution.
- Enforced configured token/time limits at the runtime boundary, required approval on elevated/critical tool calls, rejected all attempted-action replays, protected authorization capsules from backend mutation, and required workflows to cover parent criteria.
- Added an offline synthetic demonstration, architecture/trust-boundary documentation, and focused runtime tests.
- Documented that provider, real approval, project tool, isolation, and operational integrations remain project/host-specific.

## 1.8.0 — 2026-12-12

- Clarified that pricing and spend thresholds support on-demand analysis only and do not gate agent runs.
- Removed cost caps and unknown-cost blocking from task execution metadata; added an explicit on-demand cost-reporting mode to project profiles.
- Updated the runtime, provider, and usage guidance so agents maintain verified pricing metadata when asked and report unknowns without interrupting work.
- Added dependency-free task/result invariant checks, fail-closed policy-gate input validation, allowlisted result check IDs with evidence references, stable hook event IDs where host identifiers exist, and workspace-bound adapter paths.
- Reduced per-event ledger setup work and skipped pricing-registry reads for tool events and model events without token usage.
- Made the ledger fast path reject incomplete versioned schemas before handling events.
- Added reusable local check guidance and focused contract, gate, and event-idempotency tests.

## 1.7.0 — 2026-12-12

- Renamed the six role labels to Indian mythological figures across the roster, schemas, policy gate, profiles, examples, and adapter configuration. Existing meter ledger events retain their original historical role labels.

## 1.6.0 — 2026-12-12

- Added role-based logical model profiles and cost-conscious selection rules without pinning volatile provider model names.
- Extended task capsules with an optional `model_profile` and added a validated example assignment.
- Clarified that hosts may route automatically only when they support approved per-role selection and expose the actual model used.

## 1.5.0 — 2026-12-12

- Corrected the root instructions to remove the retired fixed $5 alert.
- Separated host capture coverage from cost coverage in budget checks and added authoritative expected-action counts.
- Added per-threshold alert cooldown state and removed unused monthly aggregates with a ledger-preserving migration.
- Added regression tests for rolling-window spend, unknown costs, coverage, alert cooldowns, and ledger migration.
- Added opt-in Codex and Antigravity hook adapters with explicit host-specific metering and enforcement limits.
- Added a conformance record that distinguishes configured hooks from verified live host coverage.

## 1.4.0 — 2026-12-12

- Removed the fixed $5-per-month notification from usage ingestion and separated configurable project budgets from metering.
- Added no-AI spend reporting for all-time, response, and UTC date-range queries plus a rolling-window budget checker with configurable alerts.
- Added an explicit workflow rule to identify recurring mechanical work and replace repeated token-heavy actions with safe parameterized scripts.

## 1.3.0 — 2026-12-12

- Restricted shell/check authorization to trusted, task-scoped command IDs and clarified that host adapters enforce the boundary.
- Reduced per-event alert threshold work with project/month aggregates; reports avoid rescanning the full integrity chain unless requested.
- Made duplicate event IDs reject conflicting payloads, and added response/month report controls for action detail and integrity scans.
- Fixed maintenance-checker marker matching and local link validation.

## 1.2.0 — 2026-12-12

- Added machine-readable agent-result and usage-event contracts, project profiles, adapter control requirements, and a local per-action usage/cost ledger with monthly $5 alerts and hash-chain verification.
- Added a fail-closed role/path policy gate for host adapters.
- Added a task-capsule schema and price provenance/age checks; response reports distinguish provider-reported cost from rate-card estimates.
- Added response-level usage reporting, explicit unknown-cost handling, and updated OWASP agent security and AI testing references.
- Expanded the maintenance checker to cover the new runtime and metering artifacts.

## 1.1.0 — 2026-12-12

- Added historically inspired role names, responsibilities, tool boundaries, a shared assignment contract, and serial/parallel invocation rules.
- Added independent verification, explicit human decision gates, and evidence-based handling of uncertainty; removed any implication that agents can promise 100% correctness.

## 1.0.0 — 2026-12-12

- Established a provider-neutral engineering workflow and security, AI governance, cost, and resilience baseline.
- Added IDE adapter guidance, a primary-source register, and a scheduled review process.
- Added a standard maintenance checker.
