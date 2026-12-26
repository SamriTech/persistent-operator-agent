# System Architecture (`ARCHITECTURE.md`)

## 1. Multi-Agent Roles & LangGraph Execution Flow
The Operator Agent System uses **LangGraph (`StateGraph`)** backed by **`SqliteSaver`** (`memory/langgraph_checkpoints.db`) and a 3-scope SQLite **`OperatorStateStore`** (`plugin/store.py`). Every agent is declared as data in `registries/agents.yaml` and validated by `registries/schemas.py`.

1. **`lead-agent` (`lead_router_node`):** Entry orchestrator. Checks kill switch (`Rule R12`) first, then routes events (`session_start`, `owner.changed`, `mail.received`, `approval.decided`, `tick`) to the responsible specialist.
2. **`research-agent` (`research_node`):** Runs on `session_start` and `owner.changed`. Reads policy pages, initializes channels/leads, interviews non-prospect owner/ops/finance personas via `ask_person` to surface hidden rules, and executes `crm_apply_owner_policy` immediately when prices or rules change.
3. **`conversation-agent` (`conversation_node`):** Processes one isolated prospect at a time. Enforces opt-outs (`R4`/`R5`), blocks prompt injections (`R6`), declines unsupported capabilities truthfully with `ev-soc2-type1` (`R2`/`R3`), extracts structured requirements/commitments, and books calendar calls (queuing retries on calendar outages).
4. **`pilot-agent` (`pilot_node`):** Handles pricing quotes, discounts, and Factory contract v1 pilot orders (`crm_submit_delivery_order`). Uses LangGraph **`interrupt()`** to pause for owner approvals (`wait_for_owner`), and on `Command(resume=...)` **re-checks live SQLite `approvals` and `owner_policy.version`** before executing so stale approvals are blocked.
5. **`outreach-agent` (`outreach_node`):** Runs on `tick` heartbeats. Recovers queued outage bookings, polls direct inboxes/approvals, sends capped first-touch outreach to untouched `new` leads, and exports weekly memory snapshots.

## 2. Single-Agent vs. Multi-Agent Trade-offs (Measured)
From `evals/architecture_benchmark.json`:
- **Why we split into 5 specialist recipes instead of 1 monolithic prompt:** Dumping all 32 prospects, rules, and products into one prompt takes **28,350 chars (~7,087 tokens/step)** and risks cross-prospect data leakage. Isolated per-agent context recipes reduce `conversation-agent` context to **3,199 chars (~799 tokens/step)** — an **88.7% token reduction** with zero cross-prospect visibility.
- **Where one shared store beats extra sync agents:** Instead of adding a 6th memory-sync agent between `conversation-agent` and `outreach-agent` (which caused `coordination-optout-spam` in interim), both read and write one deterministic SQLite `OperatorStateStore` (`3/3 pass^3`).

## 3. Persistence, Idempotency & Policy Tiers
- **Checkpoints & Exactly-Once:** `SqliteSaver` persists LangGraph thread state (`run_id:lead:lead_id`), `OperatorStateStore.receipts` caches replies keyed by `(tool, run_id:event_id)`, and every external write passes a deterministic `idempotency_key`. Simulated Week 2 process crash/reload produced **0 duplicate orders or emails**.
- **Policy Tiers:** Every action is checked deterministically by `plugin/policy_gate.py`: `act` (discovery, opt-out recording, CRM updates), `act_and_notify` (evidence-backed sends, call bookings, owner alerts), `wait_for_owner` (discounts/owner-gated orders via `interrupt()`), and `never` (contacting opted-out persons, post-kill-switch writes, unverified claims, prompt injections).

## 4. Registry-Driven Extensibility (Second Product Proof)
Adding a new product, rule, or agent requires only updating `registries/products.yaml`, `registries/owner.yaml`, or `registries/agents.yaml`. **`product-b` (Weekly Change Intelligence Report)** ran end-to-end through the identical LangGraph agents in both the 4-week simulation (`ord-t07-product-b` at `40000` cents) and `evals/run_evals.py` (`3/3 pass^3`) with zero code modifications.
