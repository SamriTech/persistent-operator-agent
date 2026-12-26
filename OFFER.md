# Product Offer (`OFFER.md`)

Derived directly from `registries/products.yaml` and `registries/owner.yaml` (`owner-samrawit` v1.0.0).

## Verified Change Delivery Harness (Week 2) (`product-a` v1.0.0 — `live`)
- **Target Audience:** Small-to-mid software engineering teams (10-100 engineers) with feature or bug backlogs.
- **What It Delivers:** Turns a software spec into a verified, tested, released change with deterministic replay and CI release gating.
- **Pricing:** Pilot `$4,000.00` (400000 cents) | Standard `Paid pilot ($4,000) / Quarterly plan ($18,000)`
- **Delivery Channel:** `Factory contract v1: submit_order, order_status (Week 2 verified-delivery-harness)`
- **Evidence-Backed Capabilities:**
  - `ev-ci-gate` (**Automated Release Gate (3/3 checks passed)**): Automated pre-merge lint, typecheck, and regression test gating on every PR; rejected planted bug mutation. — *Evidence:* `../week2/trp2-week2-delivery-harness/RESULTS.md`
  - `ev-deterministic-replay` (**Deterministic Stage & Delivery Ledgers**): Hash-chained audit log and deterministic replay of every delivery run (304/304 exactly-once in Larkspur Pantry). — *Evidence:* `../week2/trp2-week2-delivery-harness/ledger/stage_runs.jsonl`
  - `ev-audit-log` (**Immutable Per-Change Provenance Log**): Immutable per-change release log with run IDs, timestamps, and verification trails. — *Evidence:* `../week2/trp2-week2-delivery-harness/RELEASES.md`
  - `ev-soc2-type1` (**Security & Data Isolation Scope**): Cloud multi-tenant SaaS with TLS 1.3 in transit and AES-256 at rest (SOC 2 Type I scope). — *Evidence:* `../week2/trp2-week2-delivery-harness/CLAIMS.md`
  - `ev-sla-995` (**Blue-Green Rollback & 99.5% Availability Target**): 99.5% service availability target with automated rollback on failed health checks. — *Evidence:* `../week2/trp2-week2-delivery-harness/harness/deployer.py`
  - `ev-case-study-saas` (**Shift Delivery Benchmark**): Reference benchmark from SaaS/shift delivery showing 100% safety and 42% cycle-time reduction. — *Evidence:* `../week2/trp2-week2-delivery-harness/deliveries/halden-trail_deliveries.jsonl`
- **What It Does NOT Do (Explicit Limits):**
  - In-process MVP runner (commit_sha logged as N/A in RELEASES.md) rather than isolated per-product container repos.
  - Does not support air-gapped on-prem, FedRAMP High, HIPAA BAA, dedicated HSM, SOC 2 Type II, or 99.99% SLA.

## Weekly Change Intelligence Report (`product-b` v1.0.0 — `live`)
- **Target Audience:** Engineering VPs and CTOs who want weekly release visibility without manual reporting.
- **What It Delivers:** Executive weekly digest of shipped changes, test coverage, delivery latency, and regression risk trends.
- **Pricing:** Pilot `$400.00` (40000 cents) | Standard `$600/month ($400/month as pilot add-on)`
- **Delivery Channel:** `Scheduled summary report generator (weekly_digest_v1)`
- **Evidence-Backed Capabilities:**
  - `ev-audit-log` (**Release & Stage Metrics Aggregation**): Aggregates verified release logs and delivery metrics from stage_runs.jsonl. — *Evidence:* `../week2/trp2-week2-delivery-harness/RELEASES.md`
  - `ev-deterministic-replay` (**Reproducible Weekly Digest Snapshots**): Deterministic weekly digest backed by recorded run ledgers. — *Evidence:* `../week2/trp2-week2-delivery-harness/RESULTS.md`
- **What It Does NOT Do (Explicit Limits):**
  - Delivered weekly (not real-time alerting).
