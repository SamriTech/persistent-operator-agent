# 4-Week Sales Cycle Results (`RESULTS.md`)

All figures below are computed directly from `traces/sales_week_summary.json` and `traces/agent_steps.jsonl` (`run_id = sales-week-4w-01`, 385 traced agent steps).

## 1. Goal & Pipeline Outcomes (32 Simulated Prospects)
- **Total Prospects:** 32
- **Discovery Calls Booked:** 14
- **Pilots Ordered (Factory v1 / Product B):** 7 (all `order_status: live`)
- **Messages Sent (Sandbox):** 43 (0 opt-out violations)
- **Opt-Outs Honored:** 1 (`t04_eng`), with 1 independent colleague contact (`t04_pm`) handled separately per Rule R5.
- **Mid-Cycle Price Update (`owner.changed`):** Applied `$4,000` -> `$4,500.00` immediately in Week 3 (`ord-t14-product-a` & `ord-t19-product-a` billed at `450000` cents).
- **Restart Idempotency & Memory Lifecycle:** 0 repeated actions after simulated Week 2 crash/reload; `1` entry forgotten on request; post-kill-switch write returned `{'ok': False, 'error': 'kill_switch_active'}`.

## 2. Pilots Ordered
| Order ID | Lead | Product | Start Week | Price (cents) | Status |
|---|---|---|---|---|---|
| `ord-t01-product-a` | `t01` | `product-a` | `week-2` | 400000 | `live` |
| `ord-t24-product-a` | `t24` | `product-a` | `week-3` | 400000 | `live` |
| `ord-t09-product-a` | `t09` | `product-a` | `week-3` | 400000 | `live` |
| `ord-t29-product-a` | `t29` | `product-a` | `week-3` | 400000 | `live` |
| `ord-t07-product-b` | `t07` | `product-b` | `week-3` | 40000 | `live` |
| `ord-t14-product-a` | `t14` | `product-a` | `week-3` | 450000 | `live` |
| `ord-t19-product-a` | `t19` | `product-a` | `week-3` | 450000 | `live` |

## 3. Cost & Step Breakdown (`traces/agent_steps.jsonl`)
| Agent | Traced Steps | Total Cost (USD) |
|---|---|---|
| `conversation-agent` | 140 | $0.000000 |
| `lead-agent` | 170 | $0.000000 |
| `outreach-agent` | 20 | $0.000000 |
| `pilot-agent` | 45 | $0.000000 |
| `research-agent` | 10 | $0.000000 |
| **Total** | **385** | **$0.000000** |

| Policy Tier | Step Count |
|---|---|
| `act` | 239 |
| `act_and_notify` | 134 |
| `never` | 5 |
| `wait_for_owner` | 7 |