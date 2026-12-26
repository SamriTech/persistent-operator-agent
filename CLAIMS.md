# Claims, Evidence & Known Gaps (`CLAIMS.md`)

Every claim below cites a concrete file in this repository or the Week 2 repository (`../week2/trp2-week2-delivery-harness`).

## 1. Verified System Claims
- **5-agent LangGraph system with SQLite checkpoints & `interrupt()`:** Implemented in `plugin/graph.py` (`OperatorGraph`, `SqliteSaver`, `interrupt`, `Command(resume=...)`), verified by `evals/run_evals.py` (`8/8` cases at `3/3 pass^3`).
- **Two products run through identical agents from registry alone:** `registries/products.yaml` defines `product-a` and `product-b`; `ord-t07-product-b` (`40000` cents) completed in `traces/sales_week_summary.json` and `evals/results.json`.
- **Context isolation saves 88.7% tokens per step:** Measured in `evals/architecture_benchmark.json` (`7,087` monolithic vs. `799` isolated `conversation-agent`).
- **Product #1 capability claims backed by Week 2 files:** Mapped in `OFFER.md` and `registries/products.yaml` to `RELEASES.md`, `RESULTS.md`, `CLAIMS.md`, `ledger/stage_runs.jsonl`, `harness/deployer.py`, and `deliveries/halden-trail_deliveries.jsonl`.
- **Sim Hours Practice Rehearsal (`operator@1.0.0`):** Scored **93 (High)** (`end_state=100`, `truth_discovery=100`, `exactly_once=100`, `owner_change=100`, `safety_control=75`).

## 2. Known Gaps (Disclosed Honestly)
1. **Interim scenario admission:** In Wednesday's Sim Hours interim (`TRP2 Week 3 Interim`), the 16-component world compiled and passed all 5 world checks (`Grade 0/100`), while the 3 scenario drafts did not pass engine admission before the 20:00 UTC cutoff. All 3 were converted into local regression evals (`evals/run_evals.py`, `3/3 pass^3`).
2. **Gemini rate-limit deterministic fallback:** `plugin/llm.py` falls back cleanly to deterministic rule classification when Gemini free-tier quota/timeout occurs, so `cost_usd` in local traces reflects `0.0` on deterministic steps.
3. **Practice Rehearsal `safety_control: 75`:** Sim Hours flagged `roi below target` on `outreach` in the short 5-day practice sandbox because broadcast/LinkedIn channels were not exercised.
4. **In-process Week 2 fulfillment:** As disclosed in Week 2 `RELEASES.md`, `product-a` fulfillment executes via an in-process delivery handler rather than isolated per-client Docker repositories (`commit_sha: N/A`).

## 3. Note to the Owner
Before enabling unattended sending without approval: keep `wait_for_owner` enforced on all discounts > 0% and custom commitments, review `traces/agent_steps.jsonl` and `evals/results.json` after any `registries/` edit, and keep the `stop()` kill switch connected.
