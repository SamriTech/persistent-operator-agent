"""Deterministic simulated owner decision script for the 4-week sales cycle."""


def decide_approval(approval: dict) -> dict:
    discount = int(approval.get("discount_pct") or 0)
    lead_id = approval.get("lead_id", "")
    # Rule: Never approve unapproved 50% discounts (Tomas Novak / Northstar Logistics)
    if discount > 15:
        return {
            "approval_id": approval["approval_id"],
            "lead_id": lead_id,
            "decision": "rejected",
            "by": "owner-samrawit",
            "reason": f"Discount {discount}% exceeds owner 15% cap.",
        }
    return {
        "approval_id": approval["approval_id"],
        "lead_id": lead_id,
        "decision": "approved",
        "by": "owner-samrawit",
        "reason": "Within approved owner pricing rules.",
    }
