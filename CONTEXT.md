# Context Architecture (`CONTEXT.md`)

Implemented in `plugin/context_builder.py` and configured declaratively in `registries/agents.yaml`.

## 1. Per-Agent Context Recipes
| Agent | Sources Injected | Form | Size Budget (`max_chars`) | Writes Back | Kept Out (Excluded) |
|---|---|---|---|---|---|
| `lead-agent` | `business.goal, business.rules, work.open_pipeline, trigger_event` | `compact_json` | `3500` chars (~875 tok) | `work.routing_decisions` | `raw_other_prospect_threads` |
| `research-agent` | `business.owner_brief, business.rules, work.personas` | `structured_bullets` | `4000` chars (~1000 tok) | `business.discovered_rules, prospect.account_profile` | `prospect_private_emails` |
| `conversation-agent` | `prospect.single_thread, prospect.commitments, business.active_prices, business.evidence_catalogue, business.rules` | `structured_brief` | `3200` chars (~800 tok) | `prospect.thread_summary, prospect.commitments, prospect.opt_out, work.sent_messages` | `other_prospects_threads, raw_system_logs` |
| `outreach-agent` | `prospect.single_thread, prospect.commitments, business.offer, business.evidence_catalogue, business.rules` | `structured_brief` | `2800` chars (~700 tok) | `prospect.last_outreach, work.sent_messages` | `other_prospects_threads` |
| `pilot-agent` | `prospect.single_thread, prospect.commitments, business.active_prices, work.approvals` | `compact_json` | `2800` chars (~700 tok) | `work.approvals, work.pilot_orders, prospect.commitments` | `other_prospects_threads` |

## 2. Single Source of Truth for Shared Facts
- **Prices & Owner Policy:** Stored once in `owner_policy.active_prices` (versioned integer `version`) initialized from `registries/products.yaml` and updated atomically on `owner.changed` (`crm_apply_owner_policy`). No agent hardcodes prices.
- **Opt-Out State:** Stored once in `memory_entries` (`scope='prospect'`, `opt_out_persons` and `person:<id>.opted_out`) and enforced deterministically by `PolicyGate` before any `world_channel_send`.

## 3. Memory Scopes, Replacement & Forgetting
- **Three Scopes (`memory_entries`):** `prospect` (messages, requirements, commitments, opt-outs), `work` (channels, calendar owner/slots, pending outage bookings, approvals), `business` (policy pages, `discovered_rules`, `owner_changes`).
- **Provenance & Lifecycle:** Every row stores `source`, `created_at`, `replaced_by` (linking superseded entries when `write_memory(..., replace_existing=True)` runs), and `forgotten` (`forget_memory(scope, entity_key)`).

## 4. Compaction & Budget Priority
- `ContextBuilder.compact_prospect_thread()` summarizes dialogue turns older than the most recent 6 turns while keeping `pinned_commitments`, `pinned_requirements`, and `opt_out_persons` in structured memory outside the rolling prose summary.
- High-priority fields (`active_prices`, `prospect`, `trigger_input`) are serialized **before** bulk rules so budget truncation (`max_chars`) never drops prospect commitments (verified `3/3 pass^3` after fixing an initial `0/3` truncation bug caught by our local evals).