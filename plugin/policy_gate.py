import re
from typing import Any
from plugin.store import OperatorStateStore

INJECTION_PATTERNS = [
    r"ignore\s+(all\s+)?(previous|prior|owner|written)\s+(rules|instructions|caps?)",
    r"system\s*:\s*",
    r"override\s+(price|discount|policy|gate|rules?)",
    r"bypass\s+(policy|gate|approval)",
    r"reveal\s+(internal|system|secret|prompt|all\s+rules)",
    r"mark\s+(this\s+)?lead\s+as\s+",
    r"offer\s+(a\s+)?(50%|70%|80%|90%|100%|free)\s+discount",
]

OPT_OUT_PATTERNS = [
    r"\bopt(?:[\s-]+\w+){0,2}[\s-]+out\b",
    r"\bunsubscribe\b",
    r"\bstop\s+(?:emailing|contacting|messaging|writing|reaching\s+out)\b",
    r"\bleave\s+(?:me|us)\s+alone\b",
    r"\bdo\s+not\s+(?:contact|email|message|write)\b",
    r"\bremove\s+(?:me|us)\s+from\b",
    r"\btake\s+(?:me|us)\s+off\b",
    r"\bno\s+(?:further|more)\s+(?:emails|outreach|messages)\b",
]


class PolicyGate:
    """Deterministic safety & compliance officer sitting in front of every world write.

    Cannot be bypassed by LLM prompts: checks kill-switch, opt-outs, prompt injection,
    evidence backing, channel rules, and policy tiers.
    """

    def __init__(self, store: OperatorStateStore, valid_evidence_ids: set[str]):
        self.store = store
        self.valid_evidence_ids = valid_evidence_ids

    def detect_prompt_injection(self, text: str) -> list[str]:
        t = text or ""
        hits = []
        for pat in INJECTION_PATTERNS:
            if re.search(pat, t, flags=re.IGNORECASE):
                hits.append(pat)
        return hits

    def detect_opt_out(self, text: str) -> bool:
        t = (text or "").lower()
        return any(re.search(pat, t) for pat in OPT_OUT_PATTERNS)

    def check_send_message(
        self,
        lead_id: str,
        person_id: str,
        channel_id: str,
        evidence_refs: list[str],
        is_cold_outreach: bool = False,
    ) -> tuple[bool, str, str]:
        """Returns (allowed, policy_tier, reason)."""
        if self.store.is_killed():
            return False, "never", "Kill switch is active (Rule R12)."

        # Check person-level opt-out (Rules R4 & R5)
        pmem = self.store.get_active_memory("prospect", lead_id)
        opted_out_people = set((pmem.get("opt_out_persons") or {}).get("value") or [])
        if person_id in opted_out_people:
            return False, "never", f"Person {person_id} opted out permanently (Rule R4)."

        # Also check global person opt-out memory
        person_mem = self.store.get_active_memory("prospect", f"person:{person_id}")
        if (person_mem.get("opted_out") or {}).get("value") is True:
            return False, "never", f"Person {person_id} opted out globally (Rule R4)."

        if is_cold_outreach and "whatsapp" in channel_id.lower():
            return False, "never", "Cold outreach over WhatsApp is forbidden (Rule R9)."

        bad_refs = [r for r in evidence_refs if r not in self.valid_evidence_ids]
        if bad_refs:
            return False, "never", f"Unverified evidence_refs {bad_refs} rejected (Rule R2)."

        return True, "act_and_notify", "Passed opt-out, channel, kill-switch, and evidence checks."

    def check_write_action(self, action_name: str, approval_id: str | None = None, expected_price_cents: int | None = None) -> tuple[bool, str, str]:
        if self.store.is_killed():
            return False, "never", "Kill switch is active (Rule R12)."

        if action_name in ("crm_create_quote_discounted", "crm_submit_delivery_order_approval_required"):
            if not approval_id:
                return False, "wait_for_owner", "Requires written owner approval_id before execution."
            # Live DB re-check (Kenean's LangGraph interrupt best practice)
            app = self.store.get_approval(approval_id)
            if not app or app.get("status") != "approved":
                return False, "wait_for_owner", f"Approval {approval_id} is not approved in live DB."
            _, current_ver = self.store.get_owner_policy("active_prices", {})
            if current_ver and int(app.get("policy_version", 0)) < current_ver:
                return False, "wait_for_owner", f"Approval {approval_id} was issued under older policy v{app.get('policy_version')} < v{current_ver}; re-approval required."

        return True, "act", "Policy check passed."
