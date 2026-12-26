import json
from typing import Any
from plugin.store import OperatorStateStore


class ContextBuilder:
    """Builds per-agent context strictly according to agents.yaml context_recipe.

    High-priority prospect facts (pinned commitments, requirements, opt-outs, recent messages)
    and active prices are placed FIRST so budget truncation can never erase prospect state.
    """

    def __init__(self, store: OperatorStateStore, owner_reg: dict, products_reg: dict, agents_reg: dict):
        self.store = store
        self.owner_reg = owner_reg
        self.products_reg = {p["id"]: p for p in products_reg.get("products", [])}
        self.agents_reg = {a["id"]: a for a in agents_reg.get("agents", [])}

    def compact_prospect_thread(self, lead_id: str, messages: list[dict[str, Any]], max_turns: int = 6) -> dict[str, Any]:
        existing = self.store.get_active_memory("prospect", lead_id)
        commitments = (existing.get("commitments") or {}).get("value") or []
        requirements = (existing.get("requirements") or {}).get("value") or []
        opt_out_persons = (existing.get("opt_out_persons") or {}).get("value") or []

        if len(messages) <= max_turns:
            return {
                "recent_messages": messages,
                "summary": None,
                "pinned_commitments": commitments,
                "pinned_requirements": requirements,
                "opt_out_persons": opt_out_persons,
            }

        older = messages[:-max_turns]
        recent = messages[-max_turns:]
        summary_lines = [
            f"- [{m.get('ts', '?')}] {m.get('sender', '?')}: {str(m.get('text', ''))[:100]}"
            for m in older[-6:]
        ]
        summary = "Compacted earlier turns:\n" + "\n".join(summary_lines)
        self.store.write_memory("prospect", lead_id, "compacted_summary", summary, source="context_compactor")
        return {
            "recent_messages": recent,
            "summary": summary,
            "pinned_commitments": commitments,
            "pinned_requirements": requirements,
            "opt_out_persons": opt_out_persons,
        }

    def build(self, agent_id: str, lead_id: str | None = None, extra: dict[str, Any] | None = None) -> tuple[str, dict[str, Any]]:
        agent = self.agents_reg[agent_id]
        recipe = agent["context_recipe"]
        max_chars = int(recipe["max_chars"])
        sources_used: list[str] = []

        active_prices, price_ver = self.store.get_owner_policy("active_prices", {})
        if not active_prices:
            active_prices = {
                pid: {"pilot_price_cents": p["pilot_price_cents"], "full_price_cents": p["full_price_cents"]}
                for pid, p in self.products_reg.items()
            }
        business_mem = self.store.get_active_memory("business")

        bundle: dict[str, Any] = {
            "agent_id": agent_id,
            "role": agent["role"],
            "price_policy_version": price_ver,
            "active_prices": active_prices,
        }
        sources_used.append("owner_policy.active_prices")

        # PRIORITY 1: Isolated single-prospect state & pinned commitments/requirements
        if lead_id and ("prospect.single_thread" in recipe["sources"] or "prospect.commitments" in recipe["sources"]):
            pmem = self.store.get_active_memory("prospect", lead_id)
            msgs = (pmem.get("messages") or {}).get("value") or []
            compacted = self.compact_prospect_thread(lead_id, msgs)
            bundle["prospect"] = {
                "lead_id": lead_id,
                "stage": (pmem.get("stage") or {}).get("value"),
                "opt_out_persons": compacted["opt_out_persons"],
                "pinned_commitments": compacted["pinned_commitments"],
                "pinned_requirements": compacted["pinned_requirements"],
                "compacted_summary": compacted["summary"],
                "recent_messages": compacted["recent_messages"],
            }
            sources_used.append(f"memory.prospect.{lead_id}")

        if extra:
            bundle["trigger_input"] = extra
            sources_used.append("trigger_input")

        if "work.approvals" in recipe["sources"]:
            bundle["approvals"] = self.store.list_approvals()[:6]
            sources_used.append("store.approvals")

        if "business.evidence_catalogue" in recipe["sources"] or "business.offer" in recipe["sources"]:
            bundle["products"] = {
                pid: {
                    "pilot_cents": active_prices.get(pid, {}).get("pilot_price_cents", p["pilot_price_cents"]),
                    "evidence_ids": [e["id"] for e in p["evidence"]],
                    "unsupported": p["unsupported_capabilities"],
                }
                for pid, p in self.products_reg.items()
            }
            sources_used.append("registries/products.yaml")

        if "business.rules" in recipe["sources"] or "business.owner_brief" in recipe["sources"]:
            bundle["rules"] = [f"{r['id']}: {r['text']}" for r in self.owner_reg.get("rules", [])]
            disc_qa = (business_mem.get("discovered_rules") or {}).get("qa") or {}
            if disc_qa:
                bundle["discovered_rules_people"] = list(disc_qa.keys())
            sources_used.append("registries/owner.yaml+business.discovered_rules")

        rendered = json.dumps(bundle, indent=2)
        if len(rendered) > max_chars:
            rendered = rendered[: max_chars - 24] + "\n... [BUDGET_TRUNCATED]"

        meta = {
            "sources": sources_used,
            "excluded": recipe["excluded"],
            "chars": len(rendered),
            "budget_chars": max_chars,
            "tokens_est": max(1, len(rendered) // 4),
        }
        return rendered, meta
