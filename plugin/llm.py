import json
import os
import urllib.request
from typing import Any


def call_llm_json(prompt: str, system: str, fallback: dict[str, Any]) -> tuple[dict[str, Any], str, int, int, float]:
    """Calls Gemini (gemini-3-flash-preview) and returns (parsed_json, model, in_tok, out_tok, cost_usd).
    Falls back cleanly to deterministic rule output if offline or rate-limited.
    """
    key = (os.environ.get("GEMINI_API_KEY_2") or os.environ.get("GEMINI_API_KEY") or "").strip()
    if not key:
        return fallback, "deterministic-fallback", 0, 0, 0.0

    url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-3-flash-preview:generateContent?key={key}"
    payload = {
        "contents": [
            {
                "role": "user",
                "parts": [{"text": f"SYSTEM:\n{system}\n\nRespond ONLY with valid JSON.\n\nINPUT:\n{prompt}"}],
            }
        ],
        "generationConfig": {"temperature": 0.1, "maxOutputTokens": 700, "responseMimeType": "application/json"},
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=18) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        usage = data.get("usageMetadata") or {}
        in_tok = int(usage.get("promptTokenCount") or max(1, len(prompt) // 4))
        out_tok = int(usage.get("candidatesTokenCount") or 80)
        # Approximate Gemini Flash pricing ($0.10/1M in, $0.40/1M out)
        cost = (in_tok * 0.10 + out_tok * 0.40) / 1_000_000
        cands = data.get("candidates") or []
        text = "".join(p.get("text", "") for p in (cands[0].get("content") or {}).get("parts", [])) if cands else ""
        parsed = json.loads(text)
        return parsed, "gemini-3-flash-preview", in_tok, out_tok, cost
    except Exception:
        return fallback, "deterministic-fallback", max(1, len(prompt) // 4), 40, 0.0
