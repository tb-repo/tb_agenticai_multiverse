# Model Selection Policy

Use this policy when the host can select a model per role or task. Model names and prices change; keep exact provider model IDs in the host adapter, not in this portable policy.

## Selection order

1. Respect the user's and organization's allowed providers, models, data-handling rules, and any explicit model choice. A task-level profile cannot override those controls.
2. Identify the capability needed: routine instruction following, code generation, architecture/reasoning, security analysis, or independent review.
3. Among eligible models that meet the task's quality, context, tool, privacy, and latency needs, prefer a lower-cost option when verified provider pricing is available and the user has not specified a model. Spend-analysis thresholds do not gate model calls.
4. Escalate only when task risk/complexity warrants it or a cheaper model produces a concrete failure, contradiction, or unresolved uncertainty. Do not repeatedly retry with larger models without new evidence.
5. Use an independent provider/model family for elevated or critical verification when available and justified. Keep deterministic tests and qualified human review for critical decisions; a second model is not proof.
6. Record the provider, exact model ID, and usage for each call. If the host cannot select per agent, do not imply that it did: use the user's selected model and report that model routing is unavailable.

Never ask a model to select itself without the host's allowlist and selection policy. The host or orchestrator applies the profile; models do not gain access to unapproved providers. Do not send restricted data to a provider merely because its model appears capable.

## Logical profiles

| Profile | Use for | Cost posture |
|---|---|---|
| `role_default` | Short, routine work that does not need specialized capabilities | Use the lowest-cost eligible general model. |
| `fast_low_cost` | Requirement extraction, classification, concise clarification, bounded routine checks | Prefer a small, fast model that meets quality needs. |
| `coding` | Implementing, debugging, and explaining code | Prefer a coding-capable model; use a stronger option only for difficult changes or failed attempts. |
| `reasoning` | Non-trivial architecture, tradeoffs, multi-step analysis, ambiguity resolution | Prefer strong reasoning and sufficient context; scope inputs to limit cost. |
| `security_review` | Threat analysis, trust boundaries, abuse cases, security remediation review | Prefer a model with strong security reasoning; keep the review read-only and independently verify findings. |
| `independent_verification` | Elevated/critical verification of another model's implementation or decision | Prefer a different model family/provider when available; use only for material risk. |

## Role defaults

- **Brahma:** `role_default` for routine orchestration; `reasoning` only for complex planning or conflicting evidence.
- **Saraswati:** `fast_low_cost` for focused requirement clarification.
- **Vishvakarma:** `reasoning` for material architecture decisions.
- **Vishnu:** `coding` for implementation.
- **Shiva:** `fast_low_cost` for routine checks, `coding` for code review, and `independent_verification` for elevated/critical changes when justified.
- **Parvati:** `security_review` for elevated/critical security and governance assessments.

These are defaults, not a requirement to invoke every role. Brahma should keep work in one agent/model when specialization or segregation does not materially improve quality or risk control.

## Host adapter contract

Map logical profiles to the host's current allowlisted model IDs and verified pricing. The portable runtime accepts a mapping of profile names to `ModelBackend`; the caller must supply and maintain that mapping. If a task omits `model_profile`, the runtime applies the role defaults above, with `independent_verification` for elevated/critical Shiva steps and `security_review` for elevated/critical Parvati steps. Critical Shiva steps require a profile-to-backend mapping and reject an explicit profile other than `independent_verification` (or the role-default alias). In critical workflows with both Vishnu and Shiva, the runtime also rejects a plan if their selected provider and model IDs are identical. This enables selection in the runtime, but does not create provider adapters, verify model-family independence, or verify host model IDs. Record the mapping's owner and review date. Use provider-native automatic routing only if the host documents task-aware routing, respects the model allowlist, and exposes the selected model and usage. Otherwise, provide a recommendation or require the user to choose; do not claim automatic per-agent routing. If no eligible model satisfies the provider, privacy, or quality constraints, stop and ask the user rather than silently relaxing them. Missing or stale pricing alone is an analysis gap, not a reason to block work.
