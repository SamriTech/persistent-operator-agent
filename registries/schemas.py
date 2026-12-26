from typing import Any, Literal, Optional
from pydantic import BaseModel, Field


class OwnerRule(BaseModel):
    id: str
    owner: str
    scope: str
    text: str


class OwnerRegistry(BaseModel):
    id: str
    version: str
    name: str
    role: str
    goal_text: str
    goal_measure: str
    approval_channels: list[str]
    max_auto_discount_pct: int = 0
    rules: list[OwnerRule]


class EvidenceItem(BaseModel):
    id: str
    title: str
    file_path: str
    summary: str


class ProductEntry(BaseModel):
    id: str
    version: str
    status: Literal["draft", "live", "paused", "retired"]
    owner_id: str
    name: str
    summary: str
    target_audience: str
    pilot_price_cents: int
    full_price_cents: int
    billing_unit: str
    delivery_channel: str
    evidence: list[EvidenceItem]
    unsupported_capabilities: list[str]
    known_limits: list[str]


class ProductRegistry(BaseModel):
    products: list[ProductEntry]


class ContextRecipe(BaseModel):
    sources: list[str]
    format: str
    max_chars: int
    write_back: list[str]
    excluded: list[str]


class AgentRecord(BaseModel):
    id: str
    version: str
    inherits_from: Optional[str] = None
    role: str
    goal: str
    instructions: str
    model: str
    max_tokens_per_step: int = 800
    daily_cost_cap_usd: float = 2.0
    tools: list[str]
    policy_tiers: dict[str, Literal["act", "act_and_notify", "wait_for_owner", "never"]]
    context_recipe: ContextRecipe
    memory_scopes_read: list[Literal["prospect", "work", "business"]]
    memory_scopes_write: list[Literal["prospect", "work", "business"]]


class AgentRegistry(BaseModel):
    base_rules: list[str]
    agents: list[AgentRecord]
