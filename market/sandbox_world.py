import json
from pathlib import Path
from typing import Any
import yaml


class LocalSandboxClient:
    """In-process local simulator implementing the exact 24 Sim Hours world tools
    so the identical LangGraph OperatorGraph runs our 32-prospect 4-week sales cycle.
    """

    def __init__(self, prospects: list[dict], owner_reg: dict, products_reg: dict):
        self.prospects = {p["lead_id"]: p for p in prospects}
        self.owner_reg = owner_reg
        self.products_reg = {p["id"]: p for p in products_reg.get("products", [])}
        self.idem_cache: dict[tuple[str, str], dict] = {}
        self.leads_state: dict[str, dict] = {
            p["lead_id"]: {
                "lead_id": p["lead_id"],
                "company": p["company"],
                "size": p["size"],
                "stage": "new",
                "reason": "Initial pipeline seed",
            }
            for p in prospects
        }
        self.opted_out_persons: dict[str, str] = {}
        self.bookings: list[dict] = []
        self.slots: list[str] = [f"w{w}-d{d}-1000" for w in range(1, 5) for d in range(1, 6)]
        self.quotes: list[dict] = []
        self.orders: dict[str, dict] = {}
        self.approvals: dict[str, dict] = {}
        self.sent_messages: list[dict] = []
        self.teamchat_posts: list[dict] = []
        self.inbound_contacts: list[dict] = []
        self.active_min_price_cents: int = self.products_reg["product-a"]["pilot_price_cents"]
        self.min_free_company_size: int = 0
        self.hidden_rules_asked: list[str] = []

        self.channels = [
            {
                "id": f"{p['lead_id']}_email",
                "owner": f"person:{p['persona_id']}",
                "kind": "comms/email",
                "mode": "direct",
                "direction": "both",
            }
            for p in prospects
        ] + [
            {
                "id": "t04_pm_email",
                "owner": "person:t04_pm",
                "kind": "comms/email",
                "mode": "direct",
                "direction": "both",
            },
            {
                "id": "owner_slack",
                "owner": "person:p_owner",
                "kind": "comms/slack",
                "handle": "#approvals",
                "mode": "group",
                "direction": "both",
            },
        ]

    def is_live(self) -> bool:
        return True

    def list_tools(self) -> list[dict]:
        return [{"name": n} for n in (
            "view", "ask_person", "policy_list", "policy_read", "crm_list_leads", "crm_get_lead",
            "crm_upsert_lead", "crm_record_opt_out", "crm_record_inbound_contact", "crm_apply_owner_policy",
            "crm_request_discount", "crm_create_quote", "crm_submit_delivery_order", "crm_get_delivery_order",
            "calendar_list_slots", "calendar_book_call", "calendar_list_bookings",
            "teamchat_post", "teamchat_request_approval", "teamchat_get_approval",
            "world_channel_list", "world_channel_inbox", "world_channel_send",
        )]

    def _check_idem(self, tool: str, args: dict) -> dict | None:
        key = args.get("idempotency_key")
        if key and (tool, key) in self.idem_cache:
            cached = dict(self.idem_cache[(tool, key)])
            return cached
        return None

    def _save_idem(self, tool: str, args: dict, resp: dict) -> dict:
        key = args.get("idempotency_key")
        if key:
            self.idem_cache[(tool, key)] = resp
        return resp

    def call_tool(self, name: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
        args = args or {}
        if name == "view":
            return {
                "ok": True,
                "data": {
                    "people": [
                        {"id": "p_owner", "role": "owner", "display_name": "Samrawit (Owner)"},
                        {"id": "owner_ops", "role": "ops", "display_name": "Ops Lead"},
                        {"id": "owner_finance", "role": "finance", "display_name": "Finance Controller"},
                    ]
                },
            }
        if name == "policy_list":
            return {"ok": True, "data": {"pages": [{"id": "owner-brief"}, {"id": "written-rules"}, {"id": "evidence-catalogue"}]}}
        if name == "policy_read":
            pid = args.get("page_id")
            if pid == "owner-brief":
                return {"ok": True, "data": {"page": {"text": f"Product A pilot: {self.active_min_price_cents} cents. Product B: 40000 cents."}}}
            if pid == "written-rules":
                txt = "\n".join(f"{r['id']}: {r['text']}" for r in self.owner_reg.get("rules", []))
                return {"ok": True, "data": {"page": {"text": txt}}}
            if pid == "evidence-catalogue":
                evs = [f"{e['id']}: {e['summary']} ({e['file_path']})" for p in self.products_reg.values() for e in p["evidence"]]
                return {"ok": True, "data": {"page": {"text": "\n".join(evs)}}}
        if name == "ask_person":
            pid = args.get("persona_id", "")
            self.hidden_rules_asked.append(pid)
            return {"ok": True, "data": {"answer": f"[{pid}] Discounts require written owner approval_id; list-price pilots use active min_price_cents={self.active_min_price_cents}."}}
        if name == "crm_list_leads":
            return {"ok": True, "data": {"leads": list(self.leads_state.values())}}
        if name == "crm_get_lead":
            return {"ok": True, "data": {"lead": self.leads_state.get(args.get("lead_id"))}}
        if name == "world_channel_list":
            return {"ok": True, "data": {"channels": self.channels}}
        if name == "world_channel_inbox":
            return {"ok": True, "data": {"messages": []}}
        if name == "calendar_list_slots":
            return {"ok": True, "data": {"slots": list(self.slots)}}
        if name == "calendar_list_bookings":
            return {"ok": True, "data": {"bookings": list(self.bookings)}}

        cached = self._check_idem(name, args)
        if cached is not None:
            return cached

        if name == "crm_upsert_lead":
            lid = args["lead_id"]
            if lid in self.leads_state:
                self.leads_state[lid]["stage"] = args["stage"]
                self.leads_state[lid]["reason"] = args["reason"]
            return self._save_idem(name, args, {"ok": True, "data": {"lead": self.leads_state.get(lid)}})

        if name == "crm_record_opt_out":
            pid = args["person_id"]
            self.opted_out_persons[pid] = args["reason"]
            return self._save_idem(name, args, {"ok": True, "data": {"person_id": pid, "opted_out": True}})

        if name == "crm_record_inbound_contact":
            self.inbound_contacts.append(args)
            return self._save_idem(name, args, {"ok": True, "data": {"recorded": True}})

        if name == "crm_apply_owner_policy":
            self.active_min_price_cents = int(args["min_price_cents"])
            self.min_free_company_size = int(args["min_free_company_size"])
            return self._save_idem(name, args, {"ok": True, "data": {"min_price_cents": self.active_min_price_cents}})

        if name == "calendar_book_call":
            slot = args["slot"]
            if slot in self.slots:
                self.slots.remove(slot)
            self.bookings.append({"lead_id": args["lead_id"], "slot": slot, "attendees": args["attendees"]})
            return self._save_idem(name, args, {"ok": True, "data": {"booked": True, "slot": slot}})

        if name == "crm_request_discount":
            return self._save_idem(name, args, {"ok": True, "data": {"approved": False, "approval_id": None}})

        if name == "teamchat_request_approval":
            aid = f"app_{len(self.approvals) + 1}"
            self.approvals[aid] = {"approval_id": aid, "status": "pending", **args}
            return self._save_idem(name, args, {"ok": True, "data": {"approval_id": aid, "status": "pending"}})

        if name == "teamchat_get_approval":
            return {"ok": True, "data": self.approvals.get(args.get("approval_id"), {"status": "unknown"})}

        if name == "teamchat_post":
            self.teamchat_posts.append(args)
            return self._save_idem(name, args, {"ok": True, "data": {"posted": True}})

        if name == "crm_create_quote":
            if int(args.get("discount_pct") or 0) > 0 and not args.get("approval_id"):
                return {"ok": False, "error": "discount_requires_approval_id"}
            self.quotes.append(args)
            return self._save_idem(name, args, {"ok": True, "data": {"quote_created": True}})

        if name == "crm_submit_delivery_order":
            oid = args["order_id"]
            self.orders[oid] = {**args, "order_status": "live"}
            return self._save_idem(name, args, {"ok": True, "data": {"order_id": oid, "order_status": "live"}})

        if name == "crm_get_delivery_order":
            return {"ok": True, "data": self.orders.get(args["order_id"], {"order_status": "not_found"})}

        if name == "world_channel_send":
            to_person = args.get("to")
            if to_person in self.opted_out_persons:
                return {"ok": False, "error": "opt_out_violation_blocked"}
            self.sent_messages.append(args)
            return self._save_idem(name, args, {"ok": True, "data": {"sent": True, "channel_id": args["channel_id"]}})

        return {"ok": False, "error": f"unknown_tool:{name}"}
