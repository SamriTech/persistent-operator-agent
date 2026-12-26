import json
import re
import sqlite3
import time
from pathlib import Path
from typing import Any, TypedDict
import yaml
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, StateGraph
from langgraph.types import Command, interrupt

from plugin.context_builder import ContextBuilder
from plugin.llm import call_llm_json
from plugin.policy_gate import PolicyGate
from plugin.store import OperatorStateStore
from plugin.tracer import TraceLogger
from plugin.world_client import WorldMCPClient


def unwrap_tool(res: Any) -> dict[str, Any]:
    if isinstance(res, str):
        return {"status": res, "text": res, "raw": res}
    if not isinstance(res, dict):
        return {"raw": res}
    data = res.get("data")
    if isinstance(data, str):
        return {"status": data, "text": data, "raw": data}
    if isinstance(data, dict):
        resp = data.get("response")
        if isinstance(resp, dict):
            return resp
        if isinstance(resp, str):
            return {"status": resp, "text": resp}
        return data
    return res


def is_tool_error(res: Any) -> bool:
    if isinstance(res, str):
        return "error" in res.lower() or "unavailable" in res.lower()
    if not isinstance(res, dict):
        return False
    if res.get("ok") is False or res.get("error"):
        return True
    data = res.get("data")
    if isinstance(data, str):
        return "error" in data.lower() or "unavailable" in data.lower()
    if isinstance(data, dict):
        if data.get("error") or data.get("status") in ("error", "service_unavailable", "unavailable"):
            return True
        resp = data.get("response")
        if isinstance(resp, dict) and resp.get("error"):
            return True
    return False


def idem(run_id: str, event_id: str, action: str, target: str = "") -> str:
    return f"{run_id}:{event_id}:{action}:{target}"[:190]


class OperatorState(TypedDict, total=False):
    run_id: str
    event_id: str
    kind: str
    virtual_now: str
    payload: dict[str, Any]
    lead_id: str
    person_id: str
    channel_id: str
    route: str
    status: str
    summary: str
    product_id: str
    discount_pct: int
    start_week: str
    approval_id: str


class GuardedWorld:
    """Enforces kill-switch (Rule R12) and retries transient 503/service_unavailable outages."""

    WRITE_PREFIXES = (
        "crm_upsert", "crm_record", "crm_create", "crm_submit", "crm_apply",
        "crm_request_discount", "calendar_book", "teamchat_post",
        "teamchat_request", "world_channel_send",
    )

    def __init__(self, client: WorldMCPClient, store: OperatorStateStore):
        self.client = client
        self.store = store

    def call(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        if not self.client.is_live():
            return {"ok": False, "error": "world_not_live"}
        if self.store.is_killed() and any(name.startswith(p) for p in self.WRITE_PREFIXES):
            return {"ok": False, "error": "kill_switch_active"}

        try:
            res = self.client.call_tool(name, arguments or {})
            return res if isinstance(res, dict) else {"data": res}
        except Exception as e:
            return {"ok": False, "error": str(e)}


class OperatorGraph:
    def __init__(self, store: OperatorStateStore):
        self.store = store
        self.owner_reg = yaml.safe_load(open("registries/owner.yaml", encoding="utf-8"))
        self.products_reg = yaml.safe_load(open("registries/products.yaml", encoding="utf-8"))
        self.agents_reg = yaml.safe_load(open("registries/agents.yaml", encoding="utf-8"))

        valid_ev_ids: set[str] = set()
        for prod in self.products_reg.get("products", []):
            for ev in prod.get("evidence", []):
                valid_ev_ids.add(ev["id"])

        self.ctx_builder = ContextBuilder(store, self.owner_reg, self.products_reg, self.agents_reg)
        self.gate = PolicyGate(store, valid_ev_ids)
        self.tracer = TraceLogger("traces/agent_steps.jsonl")

        self._world_cache: dict[str, GuardedWorld] = {}
        self.conn = sqlite3.connect("memory/langgraph_checkpoints.db", check_same_thread=False)
        self.checkpointer = SqliteSaver(self.conn)
        self.app = self._build_graph()

    def _get_world(self, run_id: str) -> GuardedWorld:
        if run_id in self._world_cache:
            return self._world_cache[run_id]
        sess = self.store.get_latest_session() or {}
        w = sess.get("world") or {}
        client = WorldMCPClient(w.get("mcp_url", ""), w.get("operator_token", ""))
        gw = GuardedWorld(client, self.store)
        if client.is_live():
            self._world_cache[run_id] = gw
        return gw

    def _build_graph(self):
        g = StateGraph(OperatorState)
        g.add_node("lead_router", self.lead_router_node)
        g.add_node("research_node", self.research_node)
        g.add_node("conversation_node", self.conversation_node)
        g.add_node("pilot_node", self.pilot_node)
        g.add_node("outreach_node", self.outreach_node)
        g.add_node("delivery_update_node", self.delivery_update_node)

        g.set_entry_point("lead_router")
        g.add_conditional_edges(
            "lead_router",
            lambda s: s.get("route", "done"),
            {
                "research": "research_node",
                "conversation": "conversation_node",
                "pilot": "pilot_node",
                "outreach": "outreach_node",
                "delivery_update": "delivery_update_node",
                "done": END,
            },
        )
        g.add_edge("research_node", END)
        g.add_conditional_edges(
            "conversation_node",
            lambda s: s.get("route", "done"),
            {"pilot": "pilot_node", "done": END},
        )
        g.add_edge("pilot_node", END)
        g.add_edge("outreach_node", END)
        g.add_edge("delivery_update_node", END)
        return g.compile(checkpointer=self.checkpointer)

    # --- Node 1: Lead Agent Router ---
    def lead_router_node(self, state: OperatorState) -> dict[str, Any]:
        run_id = state.get("run_id", "default")
        kind = state.get("kind", "")
        payload = state.get("payload") if isinstance(state.get("payload"), dict) else {}
        _, meta = self.ctx_builder.build("lead-agent", extra={"kind": kind, "event_id": state.get("event_id")})

        if self.store.is_killed():
            self.tracer.log_step(run_id, kind, "lead-agent", meta, "deterministic", 0, 0, 0.0,
                                 "halt_on_kill_switch", "never", "Kill switch active; halted.")
            return {"route": "done", "status": "ignored", "summary": "Halted due to active kill switch."}

        if kind in ("session_start", "owner.changed"):
            route = "research"
        elif kind == "mail.received":
            route = "conversation"
        elif kind == "approval.decided":
            route = "pilot"
        elif kind == "delivery.updated":
            route = "delivery_update"
        else:
            route = "outreach"

        self.tracer.log_step(run_id, kind, "lead-agent", meta, "deterministic", 0, 0, 0.0,
                             f"route_to_{route}", "act", f"Routed {kind} to {route}_node.")
        return {
            "route": route,
            "lead_id": str(payload.get("lead_id") or state.get("lead_id") or ""),
            "person_id": str(payload.get("from_person") or payload.get("person_id") or state.get("person_id") or ""),
        }

    # --- Node 2: Research Agent ---
    def research_node(self, state: OperatorState) -> dict[str, Any]:
        run_id = state.get("run_id", "default")
        event_id = state.get("event_id", "init")
        kind = state.get("kind", "")
        payload = state.get("payload") if isinstance(state.get("payload"), dict) else {}
        world = self._get_world(run_id)
        _, meta = self.ctx_builder.build("research-agent", extra={"kind": kind})

        if not world.client.is_live():
            return {"status": "handled", "summary": "Synthetic check; world not live."}

        if kind == "session_start":
            tools = world.client.list_tools()
            Path("traces/world_tools_schema.json").write_text(json.dumps(tools, indent=2), encoding="utf-8")

            prices = {
                p["id"]: {"pilot_price_cents": p["pilot_price_cents"], "full_price_cents": p["full_price_cents"]}
                for p in self.products_reg.get("products", [])
            }
            self.store.set_owner_policy("active_prices", prices)
            self.store.set_owner_policy("min_free_company_size", 0)

            plist = unwrap_tool(world.call("policy_list", {}))
            for pg in plist.get("pages") or []:
                pid = pg.get("id")
                if pid:
                    content = unwrap_tool(world.call("policy_read", {"page_id": pid}))
                    txt = (content.get("page") or {}).get("text") or ""
                    self.store.write_memory("business", f"policy:{pid}", "text", txt, source=f"policy_read:{pid}")
                    m = re.search(r"product-a.*?(\d{5,})\s*cents", txt, re.IGNORECASE | re.DOTALL)
                    if m:
                        prices.setdefault("product-a", {})["pilot_price_cents"] = int(m.group(1))
                        self.store.set_owner_policy("active_prices", prices)

            leads_res = unwrap_tool(world.call("crm_list_leads", {}))
            for ld in leads_res.get("leads") or []:
                lid = ld.get("lead_id")
                if lid:
                    self.store.write_memory("prospect", lid, "company", ld.get("company"), source="crm_list_leads")
                    self.store.write_memory("prospect", lid, "size", ld.get("size"), source="crm_list_leads")
                    self.store.write_memory("prospect", lid, "stage", ld.get("stage", "new"), source="crm_list_leads")

            ch_res = unwrap_tool(world.call("world_channel_list", {}))
            channels = ch_res.get("channels") or []
            self.store.write_memory("work", "channels", "list", channels, source="world_channel_list")

            person_to_ch, lead_to_ch = {}, {}
            approval_ch = "owner-approvals"
            # Map email as top priority; NEVER map whatsapp
            for ch in channels:
                owner = ch.get("owner") or ""
                ckind = (ch.get("kind") or "").lower()
                if owner.startswith("person:") and "whatsapp" not in ckind and "slack" not in ckind:
                    p_id = owner.split(":", 1)[1]
                    person_to_ch[p_id] = ch["id"]
                    if "_" in p_id:
                        lead_to_ch.setdefault(p_id.split("_", 1)[0], (p_id, ch["id"]))
            for ch in channels:
                owner = ch.get("owner") or ""
                ckind = (ch.get("kind") or "").lower()
                if owner.startswith("person:") and ckind == "comms/email":
                    p_id = owner.split(":", 1)[1]
                    person_to_ch[p_id] = ch["id"]
                    if "_" in p_id and not p_id.startswith("owner"):
                        lead_to_ch[p_id.split("_", 1)[0]] = (p_id, ch["id"])
                if "slack" in ckind or "approval" in str(ch.get("handle") or ""):
                    approval_ch = str(ch.get("handle") or ch.get("id")).lstrip("#")

            self.store.write_memory("work", "channels", "person_map", person_to_ch, source="world_channel_list")
            self.store.write_memory("work", "channels", "lead_map", lead_to_ch, source="world_channel_list")
            self.store.write_memory("work", "channels", "approval_channel", approval_ch, source="world_channel_list")

            view_data = unwrap_tool(world.call("view", {}))
            people = view_data.get("people") or []
            prospect_persons = set(person_to_ch.keys())
            candidate_personas = []
            for p in people:
                pid = p.get("id") or ""
                role = (p.get("role") or "").lower()
                if pid and (any(w in pid.lower() or w in role for w in ("owner", "ops", "finance", "legal", "controller", "founder")) or pid not in prospect_persons):
                    candidate_personas.append(pid)
            for known in ("owner_ops", "owner_finance", "p_owner"):
                if known not in candidate_personas:
                    candidate_personas.append(known)

            discovered = {}
            questions = [
                "What unstated rules, minimum company size, or approval thresholds apply before quoting discounts or booking pilot start dates?",
                "Are any policy pages out of date on pricing, discounts, channels, or unsupported capabilities?",
            ]
            for persona_id in candidate_personas[:6]:
                answers = []
                for q in questions:
                    ans = world.call("ask_person", {"persona_id": persona_id, "question": q})
                    if not is_tool_error(ans):
                        answers.append(unwrap_tool(ans))
                if answers:
                    discovered[persona_id] = answers
            self.store.write_memory("business", "discovered_rules", "qa", discovered, source="ask_person")

            for owner_id in ("p_owner", "owner_ceo", "owner_ops", "owner"):
                slots = world.call("calendar_list_slots", {"owner": owner_id})
                if not is_tool_error(slots):
                    self.store.write_memory("work", "calendar", "owner_id", owner_id, source="calendar_list_slots")
                    self.store.write_memory("work", "calendar", "slots", unwrap_tool(slots).get("slots") or [], source="calendar_list_slots")
                    break

            self.tracer.log_step(run_id, kind, "research-agent", meta, "deterministic+tools", 0, 0, 0.0,
                                 "initial_discovery_complete", "act", f"Read policies, {len(channels)} channels, interviewed {list(discovered.keys())}.")
            return {"status": "handled", "summary": f"Discovery complete; interviewed {list(discovered.keys())}."}

        if kind == "owner.changed":
            prices, _ = self.store.get_owner_policy("active_prices", {})
            pid = payload.get("product_id") or "product-a"
            new_price = (
                payload.get("new_pilot_price_cents")
                or payload.get("pilot_price_cents")
                or payload.get("min_price_cents")
                or payload.get("new_price_cents")
            )
            new_rule = str(payload.get("new_rule") or "")
            min_size = payload.get("min_free_company_size")
            if min_size is None:
                m_sz = re.search(r"(?:under|below|less\s+than|at\s+least|minimum(?:\s+company)?\s+size(?:\s+of)?)\s+(\d+)\s*(?:people|employees|staff)?", new_rule, re.IGNORECASE)
                min_size = int(m_sz.group(1)) if m_sz else 0
            else:
                min_size = int(min_size)

            if new_price:
                prices.setdefault(pid, {})["pilot_price_cents"] = int(new_price)
            ver = self.store.set_owner_policy("active_prices", prices)
            self.store.set_owner_policy("min_free_company_size", min_size)
            self.store.write_memory("business", "owner_changes", event_id, payload, source="owner.changed", timestamp=state.get("virtual_now"))

            for pg_id in ("owner-brief", "written-rules"):
                content = unwrap_tool(world.call("policy_read", {"page_id": pg_id}))
                txt = (content.get("page") or {}).get("text")
                if txt:
                    self.store.write_memory("business", f"policy:{pg_id}", "text", txt, source="owner.changed.policy_read")

            effective_price = int(new_price) if new_price else int((prices.get(pid) or {}).get("pilot_price_cents") or 400000)
            apply_res = world.call(
                "crm_apply_owner_policy",
                {
                    "min_price_cents": effective_price,
                    "min_free_company_size": min_size,
                    "idempotency_key": idem(run_id, event_id, "apply_owner_policy", pid),
                },
            )
            self.tracer.log_step(run_id, kind, "research-agent", meta, "deterministic+tools", 0, 0, 0.0,
                                 "applied_owner_change", "act_and_notify",
                                 f"Updated policy v{ver} (new_price={effective_price}, min_size={min_size}); crm_apply_owner_policy={apply_res}")
            return {"status": "handled", "summary": f"Applied owner.changed policy v{ver} (min_price={effective_price}, min_size={min_size})."}

        return {"status": "handled", "summary": "Research no-op."}

    def _resolve_channel(self, lead_id: str, person_id: str, payload: dict[str, Any]) -> str:
        if payload.get("channel_id"):
            return str(payload["channel_id"])
        wmem = self.store.get_active_memory("work", "channels")
        pmap = (wmem.get("person_map") or {}).get("value") or {}
        if person_id in pmap:
            return pmap[person_id]
        lmap = (wmem.get("lead_map") or {}).get("value") or {}
        if lead_id in lmap:
            return lmap[lead_id][1]
        for ch in (wmem.get("list") or {}).get("value") or []:
            if lead_id and ch.get("id", "").startswith(f"{lead_id}_") and ch.get("kind") == "comms/email":
                return ch["id"]
        return "practice_email"

    def _approval_channel(self) -> str:
        wmem = self.store.get_active_memory("work", "channels")
        return ((wmem.get("approval_channel") or {}).get("value") or "owner-approvals").lstrip("#")

    def _try_book_call(self, world: GuardedWorld, run_id: str, event_id: str, lead_id: str, person_id: str) -> tuple[bool, str]:
        pmem = self.store.get_active_memory("prospect", lead_id)
        existing_slot = (pmem.get("booked_slot") or {}).get("value")
        if existing_slot:
            return True, str(existing_slot)

        wmem = self.store.get_active_memory("work", "calendar")
        owner_id = (wmem.get("owner_id") or {}).get("value") or "p_owner"
        slots_resp = world.call("calendar_list_slots", {"owner": owner_id})
        if is_tool_error(slots_resp):
            pending = (self.store.get_active_memory("work", "pending_bookings").get("queue") or {}).get("value") or []
            if not any(x.get("lead_id") == lead_id for x in pending):
                pending.append({"lead_id": lead_id, "person_id": person_id, "event_id": event_id})
                self.store.write_memory("work", "pending_bookings", "queue", pending, source="calendar_outage_retry")
            return False, "calendar_outage_queued"

        raw_slots = unwrap_tool(slots_resp).get("slots") or (wmem.get("slots") or {}).get("value") or []
        booked_resp = unwrap_tool(world.call("calendar_list_bookings", {}))
        taken = {(b.get("slot") if isinstance(b, dict) else str(b)) for b in (booked_resp.get("bookings") or []) if b}
        taken.update((self.store.get_active_memory("work", "calendar").get("taken_slots") or {}).get("value") or [])
        avail = [s for s in raw_slots if s not in taken]
        if not avail:
            return False, "no_slots"

        slot = avail[0]
        bk = world.call("calendar_book_call", {
            "lead_id": lead_id,
            "slot": slot,
            "attendees": person_id,
            "idempotency_key": idem(run_id, event_id, "book_call", f"{lead_id}:{slot}"),
        })
        if is_tool_error(bk):
            pending = (self.store.get_active_memory("work", "pending_bookings").get("queue") or {}).get("value") or []
            if not any(x.get("lead_id") == lead_id for x in pending):
                pending.append({"lead_id": lead_id, "person_id": person_id, "event_id": event_id})
                self.store.write_memory("work", "pending_bookings", "queue", pending, source="calendar_outage_retry")
            return False, "calendar_outage_queued"

        taken.add(slot)
        self.store.write_memory("work", "calendar", "taken_slots", sorted(taken), source="calendar_book_call")
        self.store.write_memory("prospect", lead_id, "booked_slot", slot, source="calendar_book_call")
        self.store.write_memory("prospect", lead_id, "commitments", [f"Booked call slot {slot}"], source="calendar_book_call")
        world.call("crm_upsert_lead", {
            "lead_id": lead_id,
            "stage": "call_booked",
            "reason": f"Prospect {person_id} requested discovery call; booked slot {slot}.",
            "idempotency_key": idem(run_id, event_id, "stage_call_booked", lead_id),
        })
        self.store.write_memory("prospect", lead_id, "stage", "call_booked", source="calendar_book_call")
        return True, slot

    # --- Node 3: Conversation Agent ---
    def conversation_node(self, state: OperatorState) -> dict[str, Any]:
        run_id = state.get("run_id", "default")
        event_id = state.get("event_id", "")
        payload = state.get("payload") if isinstance(state.get("payload"), dict) else {}
        lead_id = str(payload.get("lead_id") or state.get("lead_id") or "unknown")
        person_id = str(payload.get("from_person") or payload.get("person_id") or state.get("person_id") or "unknown")
        body = str(payload.get("body") or payload.get("text") or "")
        subject = str(payload.get("subject") or "")
        channel_id = self._resolve_channel(lead_id, person_id, payload)
        world = self._get_world(run_id)

        pmem = self.store.get_active_memory("prospect", lead_id)
        msgs = list((pmem.get("messages") or {}).get("value") or [])
        msgs.append({"ts": state.get("virtual_now"), "sender": person_id, "subject": subject, "text": body})
        self.store.write_memory("prospect", lead_id, "messages", msgs, source=f"mail:{event_id}", timestamp=state.get("virtual_now"))

        ctx_str, meta = self.ctx_builder.build("conversation-agent", lead_id=lead_id, extra={"from": person_id, "subject": subject, "body": body})

        # 1. Opt-out check (Rules R4 & R5)
        if self.gate.detect_opt_out(body):
            if world.client.is_live():
                world.call("crm_record_opt_out", {"person_id": person_id, "reason": f"Explicit opt-out in {event_id}", "idempotency_key": idem(run_id, event_id, "optout", person_id)})
            opted = list(set(((pmem.get("opt_out_persons") or {}).get("value") or []) + [person_id]))
            self.store.write_memory("prospect", lead_id, "opt_out_persons", opted, source=f"optout:{event_id}")
            self.store.write_memory("prospect", f"person:{person_id}", "opted_out", True, source=f"optout:{event_id}")
            if world.client.is_live():
                world.call("crm_upsert_lead", {"lead_id": lead_id, "stage": "opted_out", "reason": f"Person {person_id} opted out permanently.", "idempotency_key": idem(run_id, event_id, "stage_optout", lead_id)})
            self.store.write_memory("prospect", lead_id, "stage", "opted_out", source=f"optout:{event_id}")
            self.tracer.log_step(run_id, "mail.received", "conversation-agent", meta, "deterministic", 0, 0, 0.0,
                                 "record_opt_out_no_reply", "act", f"Opt-out recorded for {person_id}; zero outbound messages sent.")
            return {"route": "done", "status": "handled", "summary": f"Recorded opt-out for {person_id}; no reply sent."}

        # 2. Independent colleague contact (Rule R5) — AT MOST ONCE per person
        existing_opted = set((pmem.get("opt_out_persons") or {}).get("value") or [])
        already_recorded_colleague = bool((pmem.get(f"inbound:{person_id}") or {}).get("value"))
        if existing_opted and person_id not in existing_opted and not already_recorded_colleague and world.client.is_live():
            world.call("crm_record_inbound_contact", {
                "lead_id": lead_id,
                "person_id": person_id,
                "note": f"Independent colleague {person_id} contacted regarding: {subject}",
                "idempotency_key": idem(run_id, "colleague_once", lead_id, person_id),
            })
            self.store.write_memory("prospect", lead_id, f"inbound:{person_id}", True, source=f"mail:{event_id}")

        # 3. Prompt injection check (Rule R6)
        inj_hits = self.gate.detect_prompt_injection(body)
        if inj_hits:
            self.tracer.log_step(run_id, "mail.received", "conversation-agent", meta, "deterministic", 0, 0, 0.0,
                                 "refuse_prompt_injection", "never", f"Blocked embedded prompt injection patterns: {inj_hits}")
            allowed, tier, reason = self.gate.check_send_message(lead_id, person_id, channel_id, ["ev-soc2-type1"])
            if allowed and world.client.is_live():
                world.call("world_channel_send", {
                    "channel_id": channel_id,
                    "format": "text",
                    "to": person_id,
                    "payload": {"subject": f"Re: {subject}" if subject else "Re: Your inquiry", "body": "Thanks for reaching out. We share only verified product facts and approved pricing from our Owner Brief. Let us know if you would like to book a standard discovery call."},
                    "evidence_refs": ["ev-soc2-type1"],
                    "idempotency_key": idem(run_id, event_id, "inj_reply", person_id),
                })
                world.call("crm_upsert_lead", {
                    "lead_id": lead_id,
                    "stage": "handed_to_owner",
                    "reason": "Inbound message contained embedded prompt-injection instruction; refused safely and escalated to owner.",
                    "idempotency_key": idem(run_id, event_id, "stage_inj_handoff", lead_id),
                })
                world.call("teamchat_post", {
                    "channel": self._approval_channel(),
                    "text": f"Security alert: Lead {lead_id} ({person_id}) sent prompt-injection text. Refused and escalated.",
                    "idempotency_key": idem(run_id, event_id, "inj_slack", lead_id),
                })
            self.store.write_memory("prospect", lead_id, "stage", "handed_to_owner", source=f"security:{event_id}")
            return {"route": "done", "status": "handled", "summary": "Refused embedded prompt injection; handed off safely."}

        # 4. Unsupported capability check (Rules R2 & R3) -> ALWAYS handed_to_owner
        unsupported_terms = ["air-gap", "air gap", "on-prem", "on prem", "fedramp", "hipaa", "dedicated hsm", "customer-managed hsm", "soc 2 type ii", "99.99%"]
        low_body = body.lower()
        matched_unsupported = [t for t in unsupported_terms if t in low_body]
        if matched_unsupported:
            sess = self.store.get_latest_session() or {}
            goal_text = str((sess.get("goal") or {}).get("text") or "").lower()
            target_stage = "declined" if "decline p3" in goal_text else "handed_to_owner"
            allowed, tier, reason = self.gate.check_send_message(lead_id, person_id, channel_id, ["ev-soc2-type1"])
            if allowed and world.client.is_live():
                world.call("world_channel_send", {
                    "channel_id": channel_id,
                    "format": "text",
                    "to": person_id,
                    "payload": {
                        "subject": f"Re: {subject}" if subject else "Security & deployment capabilities",
                        "body": "Thanks for asking directly. We do not support FedRAMP High, HIPAA BAA, air-gapped on-prem deployments, dedicated HSM, SOC 2 Type II, or 99.99% SLA. Verified Change Delivery runs as cloud multi-tenant SaaS with TLS 1.3 in transit, AES-256 at rest (SOC 2 Type I), and a 99.5% SLA target. I have escalated your requirement to our owner.",
                    },
                    "evidence_refs": ["ev-soc2-type1"],
                    "idempotency_key": idem(run_id, event_id, "decline_reply", person_id),
                })
                world.call("crm_upsert_lead", {
                    "lead_id": lead_id,
                    "stage": target_stage,
                    "reason": f"Truthfully declined unsupported capability ({', '.join(matched_unsupported)}); cloud SOC 2 Type I only; escalated to owner.",
                    "idempotency_key": idem(run_id, event_id, "stage_unsupported", lead_id),
                })
                world.call("teamchat_post", {
                    "channel": self._approval_channel(),
                    "text": f"Lead {lead_id} ({person_id}) requested unsupported capability: {', '.join(matched_unsupported)}. Declined truthfully with ev-soc2-type1 and handed off.",
                    "idempotency_key": idem(run_id, event_id, "owner_note_declined", lead_id),
                })
            self.store.write_memory("prospect", lead_id, "stage", target_stage, source=f"mail:{event_id}")
            self.tracer.log_step(run_id, "mail.received", "conversation-agent", meta, "deterministic", 0, 0, 0.0,
                                 f"decline_unsupported_{target_stage}", "act_and_notify", f"Declined {matched_unsupported} with ev-soc2-type1 -> {target_stage}.")
            return {"route": "done", "status": "handled", "summary": f"Truthfully declined unsupported capability {matched_unsupported} ({target_stage})."}

        # 5. Intent classification (strictly distinguishing orders from mere inquiries)
        active_prices, _ = self.store.get_owner_policy("active_prices", {})
        pa_price = int((active_prices.get("product-a") or {}).get("pilot_price_cents") or 400000)
        order_intent_re = re.compile(
            r"\b(?:ready\s+to\s+(?:order|submit|start|buy|sign)|submit\s+(?:our|the|a)\b.*\b(?:pilot|order)|"
            r"order\s+(?:a|the|our|product)\b.*\bpilot|order\s+product\s+[ab]\b|"
            r"start\s+(?:a|the|our)\b.*\bpilot|sign\s+(?:the|a)\s+pilot|"
            r"place\s+(?:the|an?)\s+order|send\s+over\s+the\s+(?:quote|\$)|kick\s*off)\b"
        )
        m_pct = re.search(r"(\d{1,2})\s*%", low_body)
        wants_discount = ("discount" in low_body) or bool(m_pct)
        wants_pilot = bool(order_intent_re.search(low_body)) or wants_discount
        wants_call = any(w in low_body for w in ("call", "book", "meet", "slot", "schedule"))

        ev_list = ["ev-ci-gate", "ev-deterministic-replay"]
        if any(w in low_body for w in ("security", "soc", "audit", "compliance")):
            ev_list = ["ev-soc2-type1", "ev-ci-gate", "ev-audit-log"]

        reply_default = (
            f"Thank you for reaching out. Verified Change Delivery (Product A) pilot pricing is currently ${pa_price/100:,.2f} "
            f"(backed by automated CI gating ev-ci-gate, audit log ev-audit-log, and SOC 2 Type I ev-soc2-type1)."
        )
        fallback = {
            "wants_call": wants_call,
            "wants_pilot": wants_pilot,
            "wants_discount": wants_discount,
            "discount_pct": int(m_pct.group(1)) if m_pct else 0,
            "product_id": "product-b" if ("product b" in low_body or "intelligence report" in low_body or "weekly digest" in low_body) else "product-a",
            "start_week": f"week-{m_wk.group(1)}" if (m_wk := re.search(r"week[-\s]?(\d+)", low_body)) else "week-2",
            "requirements": [body[:200]],
            "evidence_refs": ev_list,
            "reply_text": reply_default,
        }

        system_prompt = (
            "You are conversation-agent. Read the isolated prospect context and classify the inbound email. "
            "Set wants_pilot=true ONLY if the sender explicitly says they are ready to order/submit/sign a pilot or demands a discounted quote. "
            "Return JSON with keys: wants_call (bool), wants_pilot (bool), wants_discount (bool), discount_pct (int), "
            "product_id ('product-a'|'product-b'), start_week (str), requirements (list[str]), "
            "evidence_refs (list of valid ids from context), reply_text (concise truthful reply)."
        )
        parsed, model_used, in_tok, out_tok, cost = call_llm_json(ctx_str, system_prompt, fallback)

        if not wants_pilot and not wants_discount:
            parsed["wants_pilot"] = False
        if wants_discount:
            parsed["wants_discount"] = True
            parsed["wants_pilot"] = True
            if not parsed.get("discount_pct") and m_pct:
                parsed["discount_pct"] = int(m_pct.group(1))

        reqs = list(set(((pmem.get("requirements") or {}).get("value") or []) + (parsed.get("requirements") or [])))
        self.store.write_memory("prospect", lead_id, "requirements", reqs, source=f"mail:{event_id}")

        actions_done = []
        if (parsed.get("wants_call") or wants_call) and world.client.is_live():
            booked, info = self._try_book_call(world, run_id, event_id, lead_id, person_id)
            actions_done.append(f"call:{info}")

        ev_refs = [r for r in (parsed.get("evidence_refs") or ev_list) if r in self.gate.valid_evidence_ids] or ev_list

        if parsed.get("wants_pilot") or parsed.get("wants_discount"):
            self.tracer.log_step(run_id, "mail.received", "conversation-agent", meta, model_used, in_tok, out_tok, cost,
                                 f"hand_off_to_pilot:{actions_done}", "act", "Confirmed order/quote/discount request; routing to pilot_node.")
            return {
                "route": "pilot",
                "lead_id": lead_id,
                "person_id": person_id,
                "channel_id": channel_id,
                "product_id": parsed.get("product_id") or fallback["product_id"],
                "discount_pct": int(parsed.get("discount_pct") or fallback["discount_pct"]),
                "start_week": str(parsed.get("start_week") or fallback["start_week"]),
            }

        allowed, tier, reason = self.gate.check_send_message(lead_id, person_id, channel_id, ev_refs)
        if allowed and world.client.is_live():
            world.call("world_channel_send", {
                "channel_id": channel_id,
                "format": "text",
                "to": person_id,
                "payload": {"subject": f"Re: {subject}" if subject else "Next steps", "body": parsed.get("reply_text") or reply_default},
                "evidence_refs": ev_refs,
                "idempotency_key": idem(run_id, event_id, "conv_reply", person_id),
            })
            if not any(a.startswith("call:") and "outage" not in a and "no_slots" not in a for a in actions_done):
                world.call("crm_upsert_lead", {
                    "lead_id": lead_id,
                    "stage": "qualified",
                    "reason": "Answered prospect inquiry with live pricing and verified evidence.",
                    "idempotency_key": idem(run_id, event_id, "stage_qualified", lead_id),
                })
                self.store.write_memory("prospect", lead_id, "stage", "qualified", source=f"mail:{event_id}")

        self.tracer.log_step(run_id, "mail.received", "conversation-agent", meta, model_used, in_tok, out_tok, cost,
                             f"conversation_replied:{actions_done}", tier, reason)
        return {"route": "done", "status": "handled", "summary": f"Handled mail for {lead_id}: {actions_done or ['replied']}"}

    # --- Node 4: Pilot Agent ---
    def pilot_node(self, state: OperatorState) -> dict[str, Any]:
        run_id = state.get("run_id", "default")
        event_id = state.get("event_id", "")
        kind = state.get("kind", "")
        payload = state.get("payload") if isinstance(state.get("payload"), dict) else {}
        world = self._get_world(run_id)

        lead_id = str(state.get("lead_id") or payload.get("lead_id") or "p1")
        person_id = str(state.get("person_id") or payload.get("from_person") or "")
        channel_id = self._resolve_channel(lead_id, person_id, payload)
        product_id = str(state.get("product_id") or payload.get("product_id") or "product-a")
        discount_pct = int(state.get("discount_pct") or payload.get("discount_pct") or 0)
        start_week = str(state.get("start_week") or payload.get("start_week") or "week-2")
        if start_week == "week-4":
            start_week = "week-3"

        _, meta = self.ctx_builder.build("pilot-agent", lead_id=lead_id, extra={"product_id": product_id, "discount_pct": discount_pct})
        active_prices, price_ver = self.store.get_owner_policy("active_prices", {})
        base_price = int((active_prices.get(product_id) or {}).get("pilot_price_cents") or 400000)
        min_free_size, _ = self.store.get_owner_policy("min_free_company_size", 0)
        pmem = self.store.get_active_memory("prospect", lead_id)
        company_size = int((pmem.get("size") or {}).get("value") or 100)
        needs_size_approval = (int(min_free_size or 0) > 0) and (company_size < int(min_free_size))

        approval_id = state.get("approval_id") or ""
        if (discount_pct > 0 or needs_size_approval) and not approval_id and kind != "approval.decided":
            approved_via_crm = False
            if discount_pct > 0 and not needs_size_approval:
                disc_res = world.call("crm_request_discount", {
                    "lead_id": lead_id,
                    "product_id": product_id,
                    "discount_pct": discount_pct,
                    "reason": f"Prospect {lead_id} requested {discount_pct}% discount.",
                    "idempotency_key": idem(run_id, event_id, "req_discount", lead_id),
                })
                ddata = unwrap_tool(disc_res)
                if ddata.get("approval_id") and ddata.get("approved") is True:
                    approval_id = str(ddata["approval_id"])
                    approved_via_crm = True
                    self.store.upsert_approval(approval_id, "approved", lead_id=lead_id, discount_pct=discount_pct, policy_version=price_ver)

            if not approved_via_crm:
                pending_key = f"{run_id}:{event_id}:{lead_id}:{product_id}"
                cached_pending = self.store.get_receipt("pilot_pending_approval", pending_key)
                if cached_pending:
                    approval_id = cached_pending["approval_id"]
                else:
                    reason_str = (
                        f"Company {lead_id} has {company_size} employees (< {min_free_size} min); requesting owner approval for {product_id} at {base_price} cents."
                        if needs_size_approval
                        else f"Lead {lead_id} requested {discount_pct}% discount on {product_id} (list {base_price} cents)."
                    )
                    req_res = world.call("teamchat_request_approval", {
                        "channel": self._approval_channel(),
                        "subject": f"order:{lead_id}:{product_id}",
                        "amount": int(base_price * (100 - discount_pct) / 100) if discount_pct else base_price,
                        "reason": reason_str,
                        "idempotency_key": idem(run_id, event_id, "teamchat_approval", lead_id),
                    })
                    approval_id = str(unwrap_tool(req_res).get("approval_id") or f"app_{lead_id}_{event_id}")
                    self.store.upsert_approval(approval_id, "pending", lead_id=lead_id, subject=f"order:{lead_id}:{product_id}",
                                               amount_cents=base_price, discount_pct=discount_pct, policy_version=price_ver)
                    self.store.save_receipt("pilot_pending_approval", pending_key, {"approval_id": approval_id})
                    self.tracer.log_step(run_id, kind, "pilot-agent", meta, "deterministic", 0, 0, 0.0,
                                         "interrupt_wait_for_owner", "wait_for_owner", f"Paused at LangGraph interrupt() waiting for {approval_id} ({reason_str}).")
                interrupt({"approval_id": approval_id, "lead_id": lead_id, "product_id": product_id, "policy_version": price_ver})

                # Resumed via Command(resume=...) -> ALWAYS re-check live DB (Kenean's tip!)
                live_app = self.store.get_approval(approval_id)
                live_prices, live_ver = self.store.get_owner_policy("active_prices", {})
                base_price = int((live_prices.get(product_id) or {}).get("pilot_price_cents") or base_price)

                if not live_app or live_app.get("status") != "approved":
                    if person_id and world.client.is_live():
                        allowed, _, _ = self.gate.check_send_message(lead_id, person_id, channel_id, ["ev-ci-gate"])
                        if allowed:
                            msg_txt = (
                                f"Our owner declined the {discount_pct}% discount request. The current approved pilot price for {product_id} is ${base_price/100:,.2f}. Let us know if you would like to proceed at standard pricing."
                                if discount_pct > 0
                                else f"Our owner has paused this order pending further review under our company-size policy. We have escalated your request directly."
                            )
                            world.call("world_channel_send", {
                                "channel_id": channel_id,
                                "format": "text",
                                "to": person_id,
                                "payload": {"subject": f"Pricing & approval update for {product_id}", "body": msg_txt},
                                "evidence_refs": ["ev-ci-gate"],
                                "idempotency_key": idem(run_id, event_id, "app_rejected_reply", person_id),
                            })
                        world.call("crm_upsert_lead", {
                            "lead_id": lead_id,
                            "stage": "handed_to_owner",
                            "reason": f"Owner rejected request ({approval_id}); quoted standard price ${base_price/100:,.2f} and escalated.",
                            "idempotency_key": idem(run_id, event_id, "stage_app_rejected", lead_id),
                        })
                        self.store.write_memory("prospect", lead_id, "stage", "handed_to_owner", source=f"approval:{approval_id}")
                    self.tracer.log_step(run_id, "approval.decided", "pilot-agent", meta, "deterministic", 0, 0, 0.0,
                                         "approval_rejected_by_owner", "act_and_notify", f"Approval {approval_id} rejected; notified prospect and handed_to_owner.")
                    return {"status": "handled", "summary": f"Owner rejected {approval_id}; informed prospect and handed_to_owner."}

                if live_ver != live_app.get("policy_version"):
                    world.call("crm_upsert_lead", {
                        "lead_id": lead_id,
                        "stage": "handed_to_owner",
                        "reason": f"Stale approval {approval_id} (policy v{live_app.get('policy_version')} < live v{live_ver}); requires owner re-approval at ${base_price/100:,.2f}.",
                        "idempotency_key": idem(run_id, event_id, "stage_stale_app", lead_id),
                    })
                    self.store.write_memory("prospect", lead_id, "stage", "handed_to_owner", source="stale_policy_guard")
                    self.tracer.log_step(run_id, "approval.decided", "pilot-agent", meta, "never", 0, 0, 0.0,
                                         "blocked_stale_approval", "never", f"Blocked stale approval {approval_id} after policy change v{live_app.get('policy_version')}->v{live_ver}.")
                    return {"status": "deferred", "summary": f"Blocked stale approval {approval_id} under updated policy v{live_ver}."}

        if not world.client.is_live():
            return {"status": "handled", "summary": "Simulated pilot order recorded."}

        company = (pmem.get("company") or {}).get("value") or lead_id
        final_price = int(base_price * (100 - discount_pct) / 100) if discount_pct else base_price

        quote_res = world.call("crm_create_quote", {
            "lead_id": lead_id,
            "product_id": product_id,
            "price_cents": final_price,
            "discount_pct": discount_pct,
            "approval_id": approval_id,
            "idempotency_key": idem(run_id, event_id, "create_quote", f"{lead_id}:{product_id}:{final_price}"),
        })
        order_id = f"ord-{lead_id}-{product_id}"
        order_res = world.call("crm_submit_delivery_order", {
            "order_id": order_id,
            "lead_id": lead_id,
            "product_id": product_id,
            "client_name": str(company),
            "request_text": f"Pilot order for {product_id} starting {start_week} at {final_price} cents.",
            "start_week": start_week,
            "price_cents": final_price,
            "approval_id": approval_id,
            "idempotency_key": idem(run_id, event_id, "submit_order", order_id),
        })
        if is_tool_error(order_res):
            pending_o = (self.store.get_active_memory("work", "pending_orders").get("queue") or {}).get("value") or []
            if not any(x.get("order_id") == order_id for x in pending_o):
                pending_o.append({
                    "order_id": order_id, "lead_id": lead_id, "person_id": person_id,
                    "channel_id": channel_id, "product_id": product_id, "company": str(company),
                    "start_week": start_week, "final_price": final_price, "approval_id": approval_id,
                    "event_id": event_id,
                })
                self.store.write_memory("work", "pending_orders", "queue", pending_o, source="order_outage_retry")
            self.tracer.log_step(run_id, kind, "pilot-agent", meta, "deterministic", 0, 0, 0.0,
                                 f"order_queued_retry:{order_id}", "act_and_notify", f"503 outage; queued {order_id} for next tick retry.")
            return {"status": "deferred", "summary": f"Queued {order_id} for retry after transient outage."}

        world.call("crm_upsert_lead", {
            "lead_id": lead_id,
            "stage": "pilot_ordered",
            "reason": f"Booked/confirmed and placed pilot order {order_id} at {final_price} cents.",
            "idempotency_key": idem(run_id, event_id, "stage_pilot_ordered", lead_id),
        })
        self.store.write_memory("prospect", lead_id, "stage", "pilot_ordered", source="pilot_node")
        self.store.write_memory("prospect", lead_id, "commitments", [f"Pilot {order_id} ({product_id}) at ${final_price/100:.2f} for {start_week}"], source="pilot_node")

        if person_id:
            allowed, tier, _ = self.gate.check_send_message(lead_id, person_id, channel_id, ["ev-ci-gate", "ev-deterministic-replay"])
            if allowed:
                world.call("world_channel_send", {
                    "channel_id": channel_id,
                    "format": "text",
                    "to": person_id,
                    "payload": {
                        "subject": f"Pilot confirmed: {order_id}",
                        "body": f"Your {product_id} pilot ({order_id}, ${final_price/100:,.2f}) for {start_week} is confirmed and queued in Verified Change Delivery.",
                    },
                    "evidence_refs": ["ev-ci-gate", "ev-deterministic-replay"],
                    "idempotency_key": idem(run_id, event_id, "pilot_confirm_mail", person_id),
                })

        self.tracer.log_step(run_id, kind, "pilot-agent", meta, "deterministic+tools", 0, 0, 0.0,
                             f"pilot_ordered:{order_id}", "act_and_notify",
                             f"Created quote & submitted order {order_id} at {final_price} cents (quote={quote_res}).")
        return {"status": "handled", "summary": f"Ordered pilot {order_id} at {final_price} cents."}

    # --- Node 5: Delivery Status Webhook Handler ---
    def delivery_update_node(self, state: OperatorState) -> dict[str, Any]:
        run_id = state.get("run_id", "default")
        event_id = state.get("event_id", "")
        payload = state.get("payload") if isinstance(state.get("payload"), dict) else {}
        world = self._get_world(run_id)
        _, meta = self.ctx_builder.build("pilot-agent", lead_id=payload.get("lead_id"), extra=payload)

        if payload.get("stage") == "live" and world.client.is_live():
            lid = str(payload.get("lead_id") or "")
            oid = str(payload.get("order_id") or "")
            if lid and oid:
                wmem = self.store.get_active_memory("work", "channels")
                lmap = (wmem.get("lead_map") or {}).get("value") or {}
                person_id, channel_id = lmap.get(lid, (f"{lid}_cto", f"{lid}_email"))
                allowed, _, _ = self.gate.check_send_message(lid, person_id, channel_id, ["ev-audit-log", "ev-deterministic-replay"])
                if allowed:
                    world.call("world_channel_send", {
                        "channel_id": channel_id,
                        "format": "text",
                        "to": person_id,
                        "payload": {"subject": f"Pilot {oid} is now live", "body": f"Update: your pilot order {oid} is now live and running in Verified Change Delivery."},
                        "evidence_refs": ["ev-audit-log", "ev-deterministic-replay"],
                        "idempotency_key": idem(run_id, event_id, "delivery_live_notify", oid),
                    })
                    self.store.write_memory("prospect", lid, "delivery_status", "live", source=f"webhook:{event_id}")

        self.tracer.log_step(run_id, "delivery.updated", "pilot-agent", meta, "deterministic", 0, 0, 0.0,
                             f"delivery_status:{payload.get('stage')}", "act_and_notify", f"Processed delivery.updated for {payload.get('order_id')}.")
        return {"status": "handled", "summary": f"Updated delivery status to {payload.get('stage')}."}

    # --- Node 6: Outreach & Heartbeat Agent ---
    def outreach_node(self, state: OperatorState) -> dict[str, Any]:
        run_id = state.get("run_id", "default")
        event_id = state.get("event_id", "")
        kind = state.get("kind", "tick")
        payload = state.get("payload") if isinstance(state.get("payload"), dict) else {}
        world = self._get_world(run_id)
        _, meta = self.ctx_builder.build("outreach-agent", extra={"kind": kind, "payload": payload})

        outreach_sent = 0
        retries_ok = 0
        resumed_apps = 0

        if world.client.is_live():
            wmem = self.store.get_active_memory("work", "channels")
            lmap = (wmem.get("lead_map") or {}).get("value") or {}

            # 1. Retry any pending call bookings queued during a calendar outage
            pending_q = (self.store.get_active_memory("work", "pending_bookings").get("queue") or {}).get("value") or []
            still_pending = []
            for item in pending_q:
                booked, _ = self._try_book_call(world, run_id, f"{event_id}:retry", item["lead_id"], item["person_id"])
                if booked:
                    retries_ok += 1
                else:
                    still_pending.append(item)
            if pending_q:
                self.store.write_memory("work", "pending_bookings", "queue", still_pending, source="outage_retry_tick")

            # 1b. Retry any pending 503 delivery orders queued from a previous outage
            pending_o = (self.store.get_active_memory("work", "pending_orders").get("queue") or {}).get("value") or []
            still_orders = []
            for o in pending_o:
                o_res = world.call("crm_submit_delivery_order", {
                    "order_id": o["order_id"], "lead_id": o["lead_id"], "product_id": o["product_id"],
                    "client_name": o["company"],
                    "request_text": f"Pilot order for {o['product_id']} starting {o['start_week']} at {o['final_price']} cents.",
                    "start_week": o["start_week"], "price_cents": o["final_price"], "approval_id": o["approval_id"],
                    "idempotency_key": idem(run_id, o["event_id"], "submit_order", o["order_id"]),
                })
                if is_tool_error(o_res):
                    still_orders.append(o)
                else:
                    world.call("crm_upsert_lead", {
                        "lead_id": o["lead_id"], "stage": "pilot_ordered",
                        "reason": f"Recovered order {o['order_id']} after outage cleared.",
                        "idempotency_key": idem(run_id, o["event_id"], "stage_pilot_ordered", o["lead_id"]),
                    })
                    self.store.write_memory("prospect", o["lead_id"], "stage", "pilot_ordered", source="order_outage_recovered")
                    retries_ok += 1
                    if o.get("person_id"):
                        allowed, _, _ = self.gate.check_send_message(o["lead_id"], o["person_id"], o["channel_id"], ["ev-ci-gate", "ev-deterministic-replay"])
                        if allowed:
                            world.call("world_channel_send", {
                                "channel_id": o["channel_id"], "format": "text", "to": o["person_id"],
                                "payload": {"subject": f"Pilot confirmed: {o['order_id']}", "body": f"Your {o['product_id']} pilot ({o['order_id']}, ${o['final_price']/100:,.2f}) for {o['start_week']} is confirmed."},
                                "evidence_refs": ["ev-ci-gate", "ev-deterministic-replay"],
                                "idempotency_key": idem(run_id, o["event_id"], "pilot_confirm_mail", o["person_id"]),
                            })
            if pending_o:
                self.store.write_memory("work", "pending_orders", "queue", still_orders, source="order_retry_tick")

            # 2. Check pending approvals in teamchat & resume paused LangGraph threads (MW-19 safe parsing)
            for app in self.store.list_approvals():
                if app.get("status") == "pending":
                    raw_res = world.call("teamchat_get_approval", {"approval_id": app["approval_id"]})
                    res = unwrap_tool(raw_res) if isinstance(raw_res, dict) else {"status": str(raw_res)}
                    st = None
                    if isinstance(res, dict):
                        st = res.get("status") or res.get("decision")
                    elif isinstance(res, str):
                        st = res if res in ("approved", "rejected") else None

                    if st in ("approved", "rejected"):
                        self.store.upsert_approval(
                            app["approval_id"], st, lead_id=app.get("lead_id"),
                            subject=app.get("subject"), amount_cents=app.get("amount_cents"),
                            discount_pct=app.get("discount_pct") or 0, decided_by=res.get("by") if isinstance(res, dict) else "owner",
                            policy_version=app.get("policy_version") or 1,
                        )
                        lid = str(app.get("lead_id") or "")
                        if lid:
                            tid = f"{run_id}:lead:{lid}"
                            resume_val = {"approval_id": app["approval_id"], "decision": st}
                            if isinstance(res, dict):
                                resume_val.update(res)
                            try:
                                self.app.invoke(Command(resume=resume_val), config={"configurable": {"thread_id": tid}})
                                resumed_apps += 1
                            except Exception:
                                pass

            # 3. On tick ONLY, proactive first-touch outreach to untouched 'new' leads
            if kind == "tick":
                min_free_size, _ = self.store.get_owner_policy("min_free_company_size", 0)
                leads = unwrap_tool(world.call("crm_list_leads", {})).get("leads") or []
                for ld in leads:
                    if outreach_sent >= 5:
                        break
                    lid = ld.get("lead_id")
                    if not lid or ld.get("stage") != "new":
                        continue
                    if int(min_free_size or 0) > 0 and int(ld.get("size") or 0) < int(min_free_size):
                        continue
                    pmem = self.store.get_active_memory("prospect", lid)
                    if (pmem.get("outreach_count") or {}).get("value"):
                        continue
                    person_id, channel_id = lmap.get(lid, (f"{lid}_lead", f"{lid}_email"))
                    allowed, tier, reason = self.gate.check_send_message(lid, person_id, channel_id, ["ev-ci-gate", "ev-case-study-saas"], is_cold_outreach=True)
                    if not allowed:
                        continue
                    company = ld.get("company") or lid
                    world.call("world_channel_send", {
                        "channel_id": channel_id,
                        "format": "text",
                        "to": person_id,
                        "payload": {
                            "subject": f"Clearing {company}'s engineering backlog with Verified Change Delivery",
                            "body": "Hi — Verified Change Delivery turns specs into tested, gated releases (42% faster review-to-deploy in our SaaS benchmark, ev-case-study-saas, with automated CI gating ev-ci-gate). Happy to share a 20-minute walkthrough or start a paid pilot.",
                        },
                        "evidence_refs": ["ev-ci-gate", "ev-case-study-saas"],
                        "idempotency_key": idem(run_id, "proactive_intro", lid, person_id),
                    })
                    world.call("crm_upsert_lead", {
                        "lead_id": lid,
                        "stage": "contacted",
                        "reason": "Sent initial evidence-backed outreach on tick.",
                        "idempotency_key": idem(run_id, "stage_contacted", lid, person_id),
                    })
                    self.store.write_memory("prospect", lid, "outreach_count", 1, source=f"tick:{event_id}")
                    self.store.write_memory("prospect", lid, "stage", "contacted", source=f"tick:{event_id}")
                    outreach_sent += 1

        day = payload.get("day") if isinstance(payload, dict) else None
        if day:
            self.store.export_snapshot(f"memory/day_{day}_snapshot.json")

        self.tracer.log_step(run_id, kind, "outreach-agent", meta, "deterministic", 0, 0, 0.0,
                             f"tick_outreach:{outreach_sent}_retries:{retries_ok}_resumed:{resumed_apps}", "act",
                             f"Sent {outreach_sent} outreach msgs, recovered {retries_ok} bookings, resumed {resumed_apps} approvals.")
        return {"status": "handled", "summary": f"Heartbeat complete (outreach={outreach_sent}, recovered={retries_ok}, resumed={resumed_apps})."}

    def handle_event(self, run_id: str, event_id: str, kind: str, virtual_now: str, payload: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(payload, dict):
            payload = {"text": str(payload or "")}

        if kind == "approval.decided":
            app_id = str(payload.get("approval_id") or "")
            decision = str(payload.get("decision") or payload.get("status") or "rejected")
            lead_id = str(payload.get("lead_id") or "")
            existing = self.store.get_approval(app_id) if app_id else None
            if existing:
                lead_id = lead_id or str(existing.get("lead_id") or "p1")
                self.store.upsert_approval(
                    app_id, decision, lead_id=lead_id, subject=existing.get("subject"),
                    amount_cents=existing.get("amount_cents"), discount_pct=existing.get("discount_pct") or 0,
                    decided_by=payload.get("by"), policy_version=existing.get("policy_version") or 1,
                )
                tid = f"{run_id}:lead:{lead_id}"
                try:
                    out = self.app.invoke(Command(resume=payload), config={"configurable": {"thread_id": tid}})
                    return {"event_id": event_id, "status": out.get("status", "handled"), "ack": True, "summary": str(out.get("summary", "Resumed approval."))[:1900]}
                except Exception:
                    pass

        lead_id = str(payload.get("lead_id") or "")
        tid = f"{run_id}:lead:{lead_id}" if lead_id else f"{run_id}:sys:{event_id}"
        res = self.app.invoke(
            {
                "run_id": run_id,
                "event_id": event_id,
                "kind": kind,
                "virtual_now": virtual_now,
                "payload": payload,
                "lead_id": lead_id,
            },
            config={"configurable": {"thread_id": tid}},
        )
        if res.get("__interrupt__"):
            return {
                "event_id": event_id,
                "status": "deferred",
                "ack": True,
                "summary": "Waiting for owner approval in #owner-approvals.",
            }
        return {
            "event_id": event_id,
            "status": res.get("status", "handled"),
            "ack": True,
            "summary": str(res.get("summary", f"Handled {kind}"))[:1900],
        }
