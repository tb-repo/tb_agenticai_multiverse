# Usage Metering and Cost Alerts

## What is captured

The local meter stores one event for every model request and every tool action submitted by an installed host adapter. Events are grouped by stable `project_id` and `response_id`; they record agent/provider/model IDs, action IDs, timestamps, input/output/cached token counts where reported, and cost basis. It deliberately does not store prompts, completions, or source content. The meter does not impose a fixed $5 alert or monthly budget window.

The database is local at `.agent-standard/usage-ledger.sqlite3` by default, excluded from version control, and uses immutable event rows, idempotent event IDs, and a SHA-256 hash chain. Reusing an event ID with different event data is rejected; an observation timestamp difference alone is ignored on replay. Adapters derive event IDs from stable host action identifiers where available; when a host supplies no stable identifier, duplicate detection cannot be guaranteed. The `verify` command detects accidental/direct row tampering, but it is not tamper-proof against an administrator who can rewrite the database and chain. Response reports do not rescan the full integrity chain by default; run `verify` when requested or as part of a user-configured audit. The database is not encrypted by this tool; protect it with OS file permissions and disk encryption, and do not place it in an unapproved shared/cloud backup. Back it up securely if usage history must survive machine loss. Do not commit the database.

## Important accuracy limits

- **Complete capture requires an adapter.** Every host/provider adapter must call the meter after every model request and tool action, including failed or retried requests. Hosted IDE conversations cannot be intercepted universally by this provider-neutral package. An adapter must prove its coverage and report missed/unknown events; do not claim complete tracking until verified for that host.
- **Tokens are authoritative only when reported by the provider.** The meter does not estimate missing token counts. An event with unavailable usage is recorded as incomplete and appears in reports.
- **Cost uses provider-reported USD when available; otherwise it uses an exact provider/model rate record.** Rate-card cost is an estimate, not necessarily the invoice amount. Taxes, reseller discounts, committed-use credits, regional/priority tiers, non-token charges, and invoice adjustments can differ. Preserve both provider-reported and calculated amounts if the adapter has both, reconcile to billing exports, and report the variance.
- **Do not invent rates.** Add exact model/version, `rate_key` (region/tier/mode), currency, effective dates, USD per-million input, cached-input and output prices, source URL, and verification date to `pricing.json`. Rates older than 90 days from their verification date are treated as stale; recheck them against provider pricing. The meter snapshots the selected rate into each event. Unknown/ambiguous/stale rates produce unknown cost, never a guessed amount.
- If provider usage or a usable rate is unavailable, record and report **cost unknown/incomplete** when usage analysis is requested. Missing cost metadata does not pause or block agent work. A spend threshold cannot account for unknown costs.

## On-demand spend reporting and configurable budgets

`spend_report.py` is a deterministic local command; it makes no AI calls. With no date bounds it reports all recorded spend for a project. It can also report one response or a UTC date range. The existing `usage_meter.py report` command remains useful for response and current-month summaries. Optional host hooks are documented in [PROVIDER_ADAPTERS.md](PROVIDER_ADAPTERS.md); their current event/coverage limits must remain visible.

`budget_check.py` is separate from the meter and agent runtime. Copy `budgets.example.json` to local `budgets.json`, choose a per-project `budget_usd`, rolling `window_hours`, alert thresholds, and `alert_cooldown_hours`, then run it when you want a spend analysis. It compares known recorded USD spend against those values and prints JSON alerts and coverage; unknown-cost events remain explicit. Capture coverage is complete only when the caller supplies the authoritative `--expected-actions` count for the same rolling window. Exit codes describe report status only: 0 means complete coverage and below threshold, 1 means incomplete/unverifiable coverage or configuration errors, and 2 means a configured threshold was reached. None of these results controls whether agents run. Alert notifications are deduplicated per project/threshold during the configured cooldown using `.agent-standard/budget-alert-state.sqlite3`. Scheduling or connecting output to a notification service is optional.

## Adapter event contract

Emit one JSON object per action conforming to [usage-event.schema.json](usage-event.schema.json). Use unique stable IDs for idempotency and one `response_id` for all work contributing to a user-visible response. `cached_input_tokens` is a subset of `input_tokens`; `output_tokens` includes reasoning tokens when the provider counts them there. For tool actions with no model usage, set `usage_status` to `not_applicable`. Report a known zero cost explicitly as `provider_reported_cost_usd: "0"`; leave it absent only when cost is unknown. For unavailable usage use `unavailable`; never put zero to mean unknown.

Example model event (illustrative token counts; no vendor price is assumed):

```json
{
  "event_id": "01JEXAMPLECALL00000000000001",
  "project_id": "my-service",
  "response_id": "response-2026-12-12-001",
  "action_id": "action-001",
  "action_type": "model",
  "agent": "Brahma",
  "provider": "provider-id",
  "model": "exact-model-id-from-provider",
  "rate_key": "standard-default-tier",
  "timestamp_utc": "2026-12-12T12:00:00Z",
  "usage_status": "complete",
  "input_tokens": 1200,
  "cached_input_tokens": 200,
  "output_tokens": 350
}
```

## Commands

```powershell
python .agent-standard/usage_meter.py record --event .agent-standard/event.json
python .agent-standard/usage_meter.py report --project-id my-service --response-id response-2026-12-12-001
python .agent-standard/usage_meter.py report --project-id my-service --response-id response-2026-12-12-001 --expected-actions 7
python .agent-standard/usage_meter.py report --project-id my-service
python .agent-standard/usage_meter.py verify
python .agent-standard/spend_report.py --project-id my-service
python .agent-standard/spend_report.py --project-id my-service --from-utc 2026-12-01T00:00:00Z --to-utc 2027-01-01T00:00:00Z
python .agent-standard/budget_check.py --project-id my-service --expected-actions 18
```

Reports return exact token counts for complete model events, action counts, and unknown-cost calls. Provider-reported USD is preferred; verified rate-card costs are estimates. `pricing.json` starts empty intentionally because no provider or model was selected; configure verified rates before expecting rate-card estimates. For response reports, adapters should supply the action count from their interception layer so capture coverage can be checked. Agents can maintain verified model/rate metadata in `pricing.json` when asked; every rate needs an exact provider/model/rate key, effective dates, source URL, and verification date. Do not invent missing prices. Run `spend_report.py` or `budget_check.py` on demand; pricing and thresholds are analysis inputs, not execution limits.
