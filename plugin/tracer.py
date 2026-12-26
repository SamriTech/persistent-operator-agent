import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


class TraceLogger:
    """Writes every agent step, context input, model cost, policy tier, and decision to traces/."""

    def __init__(self, path: str = "traces/agent_steps.jsonl"):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def log_step(
        self,
        run_id: str,
        trigger: str,
        agent_id: str,
        context_meta: dict[str, Any],
        model: str,
        input_tokens: int,
        output_tokens: int,
        cost_usd: float,
        action: str,
        policy_tier: str,
        reason: str,
        extra: dict[str, Any] | None = None,
    ) -> str:
        trace_id = f"tr_{uuid.uuid4().hex[:12]}"
        rec = {
            "trace_id": trace_id,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "run_id": run_id,
            "trigger": trigger,
            "agent_id": agent_id,
            "context_sources": context_meta.get("sources", []),
            "context_excluded": context_meta.get("excluded", []),
            "context_chars": context_meta.get("chars", 0),
            "context_tokens_est": context_meta.get("tokens_est", 0),
            "model": model,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "cost_usd": round(cost_usd, 6),
            "action": action,
            "policy_tier": policy_tier,
            "reason": reason,
            "extra": extra or {},
        }
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec) + "\n")
        return trace_id
