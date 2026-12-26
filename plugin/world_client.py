import json
import time
from typing import Any, Optional
import requests


class WorldMCPClient:
    """Client for calling Sim Hours world tools at world.mcp_url using operator_token.

    Analogy: The internal office phone line that lets our agents read CRM leads,
    check owner rules, send sandbox emails, book calendar calls, and ask people questions.
    Supports Streamable HTTP (initialize -> Mcp-Session-Id -> tools/list & tools/call)
    and parses both JSON and SSE (text/event-stream) responses.
    """

    def __init__(self, mcp_url: str, operator_token: str):
        self.mcp_url = (mcp_url or "").strip()
        self.token = (operator_token or "").strip()
        self.session_id: Optional[str] = None
        self.protocol_version: str = "2025-03-26"
        self.http = requests.Session()
        adapter = requests.adapters.HTTPAdapter(max_retries=3, pool_connections=10, pool_maxsize=10)
        self.http.mount("https://", adapter)
        self._initialized = False

    def is_live(self) -> bool:
        return self.mcp_url.startswith("https://") and bool(self.token)

    def _headers(self) -> dict[str, str]:
        h = {
            "Authorization": f"Bearer {self.token}",
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        if self.session_id:
            h["Mcp-Session-Id"] = self.session_id
        if self._initialized and self.protocol_version:
            h["MCP-Protocol-Version"] = self.protocol_version
        return h

    def _parse_response(self, resp: requests.Response) -> dict[str, Any]:
        sid = resp.headers.get("Mcp-Session-Id") or resp.headers.get("mcp-session-id")
        if sid:
            self.session_id = sid
        ctype = (resp.headers.get("Content-Type") or "").lower()
        text = resp.text or ""
        if "text/event-stream" in ctype or text.lstrip().startswith("data:"):
            last_json = {}
            for line in text.splitlines():
                line = line.strip()
                if line.startswith("data:"):
                    payload = line[5:].strip()
                    if payload and payload != "[DONE]":
                        try:
                            last_json = json.loads(payload)
                        except Exception:
                            pass
            return last_json
        try:
            return resp.json()
        except Exception:
            return {"raw": text, "status_code": resp.status_code}

    def initialize(self) -> dict[str, Any]:
        if not self.is_live():
            return {}
        payload = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": self.protocol_version,
                "capabilities": {},
                "clientInfo": {"name": "samrawit-operator-v1", "version": "1.0.0"},
            },
        }
        resp = self.http.post(self.mcp_url, json=payload, headers=self._headers(), timeout=20)
        data = self._parse_response(resp)
        pv = ((data.get("result") or {}).get("protocolVersion"))
        if pv:
            self.protocol_version = pv
        self._initialized = True
        # Send notifications/initialized (best-effort)
        notif = {"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}}
        try:
            self.http.post(self.mcp_url, json=notif, headers=self._headers(), timeout=10)
        except Exception:
            pass
        return data

    def list_tools(self) -> list[dict[str, Any]]:
        if not self.is_live():
            return []
        if not self._initialized:
            self.initialize()
        payload = {"jsonrpc": "2.0", "id": int(time.time() * 1000) % 1000000, "method": "tools/list", "params": {}}
        resp = self.http.post(self.mcp_url, json=payload, headers=self._headers(), timeout=20)
        data = self._parse_response(resp)
        return ((data.get("result") or {}).get("tools")) or []

    def call_tool(self, name: str, arguments: Optional[dict[str, Any]] = None) -> Any:
        if not self.is_live():
            return {"error": "world_not_live"}
        if not self._initialized:
            self.initialize()
        payload = {
            "jsonrpc": "2.0",
            "id": int(time.time() * 1000) % 1000000,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments or {}},
        }
        resp = self.http.post(self.mcp_url, json=payload, headers=self._headers(), timeout=25)
        data = self._parse_response(resp)
        res = data.get("result")
        if not res:
            return data
        if "structuredContent" in res:
            return res["structuredContent"]
        for c in res.get("content") or []:
            if c.get("type") == "text":
                try:
                    return json.loads(c["text"])
                except Exception:
                    return c["text"]
        return res
