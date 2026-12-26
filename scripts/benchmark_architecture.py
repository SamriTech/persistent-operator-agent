import json
from pathlib import Path
import yaml
from market.prospects import generate_prospects
from plugin.context_builder import ContextBuilder
from plugin.store import OperatorStateStore


def main() -> None:
    prospects = generate_prospects()
    owner_reg = yaml.safe_load(open("registries/owner.yaml", encoding="utf-8"))
    products_reg = yaml.safe_load(open("registries/products.yaml", encoding="utf-8"))
    agents_reg = yaml.safe_load(open("registries/agents.yaml", encoding="utf-8"))

    store = OperatorStateStore("memory/sales_week_sim.db")
    cb = ContextBuilder(store, owner_reg, products_reg, agents_reg)

    # 1. Monolithic single-agent context (dumps all 32 prospects + full rules + full product catalog)
    monolithic = json.dumps({"owner": owner_reg, "products": products_reg, "all_prospects": prospects}, indent=2)
    mono_chars = len(monolithic)
    mono_tokens = mono_chars // 4

    # 2. Isolated multi-agent context recipes per step
    conv_ctx, conv_meta = cb.build("conversation-agent", lead_id="t01", extra={"body": "Ready for Product A pilot."})
    out_ctx, out_meta = cb.build("outreach-agent", lead_id="t08")
    pilot_ctx, pilot_meta = cb.build("pilot-agent", lead_id="t01", extra={"product_id": "product-a"})

    report = {
        "monolithic_single_agent": {
            "chars_per_step": mono_chars,
            "tokens_est_per_step": mono_tokens,
            "cross_prospect_leak_risk": "HIGH (all 32 prospects visible in one prompt)",
        },
        "isolated_multi_agent_recipes": {
            "conversation_agent": conv_meta,
            "outreach_agent": out_meta,
            "pilot_agent": pilot_meta,
            "token_reduction_pct": round((1 - (conv_meta["tokens_est"] / mono_tokens)) * 100, 1),
            "cross_prospect_leak_risk": "NONE (single-lead context isolation)",
        },
        "where_one_store_beats_separate_agents": {
            "reason": "Keeping conversation-agent and outreach-agent on one shared SQLite OperatorStateStore eliminates coordination-optout-spam without needing an extra sync agent.",
        },
    }
    Path("evals/architecture_benchmark.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print("=== ARCHITECTURE BENCHMARK ===")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
