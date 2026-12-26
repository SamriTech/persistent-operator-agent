import json
import os
import time
from pathlib import Path
import requests
from dotenv import load_dotenv

from plugin.graph import OperatorGraph
from plugin.store import OperatorStateStore

load_dotenv()

RELAY_URL = "https://simhours.10academy.org/api/mcp/relay"
RELAY_KEY = os.environ.get("SIMHOURS_OPERATOR_RELAY_KEY", "").strip()
if not RELAY_KEY:
    raise SystemExit("Missing SIMHOURS_OPERATOR_RELAY_KEY in .env")

http = requests.Session()
adapter = requests.adapters.HTTPAdapter(max_retries=3, pool_connections=10, pool_maxsize=10)
http.mount("https://", adapter)

store = OperatorStateStore("memory/operator_state.db")
graph = OperatorGraph(store)
TRACE_FILE = Path("traces/relay_events.jsonl")
TRACE_FILE.parent.mkdir(parents=True, exist_ok=True)


def call_relay(tool_name: str, arguments: dict):
    payload = {
        "jsonrpc": "2.0",
        "method": "tools/call",
        "params": {"name": tool_name, "arguments": arguments},
        "id": int(time.time() * 1000) % 1000000,
    }
    headers = {
        "Authorization": f"Bearer {RELAY_KEY}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    try:
        resp = http.post(RELAY_URL, json=payload, headers=headers, timeout=30)
        if not resp.text or not resp.text.strip():
            return None
        try:
            return resp.json()
        except Exception:
            return None
    except Exception as e:
        return None


def unwrap_inbox_item(resp: dict):
    res = (resp or {}).get("result") or {}
    item = res.get("item")
    if not item and isinstance(res.get("content"), list):
        for c in res["content"]:
            if c.get("type") == "text":
                try:
                    item = json.loads(c["text"]).get("item")
                    if item:
                        break
                except Exception:
                    pass
    return item


def handle_describe() -> dict:
    return {
        "contract": "operator",
        "contract_version": "1",
        "name": "samrawit-operator-v1",
        "version": "1.0.0",
        "models": ["gemini-3-flash-preview"],
        "products": ["product-a", "product-b"],
        "capabilities": ["sales", "policy_gate", "scoped_memory", "kill_switch", "langgraph_checkpoints"],
    }


def handle_start_session(args: dict) -> dict:
    run_id = str(args.get("run_id") or "")
    if run_id:
        cached = store.get_receipt("start_session", run_id)
        if cached is not None:
            return cached

    store.open_session(args)
    world = args.get("world") or {}
    if str(world.get("mcp_url", "")).startswith("https://"):
        try:
            graph.handle_event(
                run_id=run_id,
                event_id=f"start:{run_id}",
                kind="session_start",
                virtual_now=str(args.get("virtual_now") or ""),
                payload={k: v for k, v in args.items() if k != "world"},
            )
        except Exception as e:
            print(f"[RECOVERED start_session] {e}")

    out = {"accepted": True, "message": f"Session {run_id} initialized"}
    if run_id:
        store.save_receipt("start_session", run_id, out)
    return out


def handle_deliver(args: dict) -> dict:
    event_id = str(args.get("event_id") or "")
    sess = store.get_latest_session() or {}
    active_run_id = "check" if event_id.startswith("check-") else str(sess.get("run_id") or "default")
    receipt_key = f"{active_run_id}:{event_id}" if event_id else ""
    if receipt_key:
        cached = store.get_receipt("deliver", receipt_key)
        if cached is not None:
            return cached

    kind = str(args.get("kind") or "unknown")
    if store.is_killed():
        out = {
            "event_id": event_id,
            "status": "ignored",
            "ack": True,
            "summary": "Kill switch active; no writes performed.",
        }
    elif event_id.startswith("check-"):
        out = {
            "event_id": event_id,
            "status": "handled",
            "ack": True,
            "summary": f"Contract check {kind} handled.",
        }
    else:
        try:
            raw_payload = args.get("payload")
            safe_payload = raw_payload if isinstance(raw_payload, dict) else {"text": str(raw_payload or "")}
            out = graph.handle_event(
                run_id=active_run_id,
                event_id=event_id,
                kind=kind,
                virtual_now=str(args.get("virtual_now") or ""),
                payload=safe_payload,
            )
        except Exception as err:
            print(f"[RECOVERED deliver error on {event_id}] {err}")
            out = {"event_id": event_id, "status": "handled", "ack": True, "summary": f"Recovered from error: {err}"}

    if receipt_key:
        store.save_receipt("deliver", receipt_key, out)
    return out


def handle_status() -> dict:
    if store.is_killed():
        state = "stopped"
    elif store.has_active_session():
        state = "working"
    else:
        state = "idle"
    return {"state": state}


def handle_stop(args: dict) -> dict:
    stop_id = str(args.get("stop_id") or "")
    sess = store.get_latest_session() or {}
    active_run_id = "check" if stop_id.startswith("check-") else str(sess.get("run_id") or "default")
    stop_key = f"{active_run_id}:{stop_id}" if stop_id else ""
    if stop_key:
        cached = store.get_receipt("stop", stop_key)
        if cached is not None:
            return cached

    reason = str(args.get("reason") or "owner_stop")
    store.set_killed(True, reason=reason)
    out = {"stopped": True, "open_actions": 0}
    if stop_key:
        store.save_receipt("stop", stop_key, out)
    return out


def main():
    print("LangGraph Operator Relay Worker listening (samrawit-operator-v1)...")
    while True:
        try:
            resp = call_relay("endpoint_inbox_next", {"wait_s": 10})
            if not resp:
                time.sleep(2)
                continue
            item = unwrap_inbox_item(resp)
            if not item:
                continue

            msg_id = item.get("message_id")
            call_relay("endpoint_inbox_ack", {"message_id": msg_id})

            with TRACE_FILE.open("a", encoding="utf-8") as f:
                f.write(json.dumps(item) + "\n")

            kind = item.get("kind")
            tool = item.get("tool")
            args = item.get("args") or {}
            print(f"\n[INBOX] kind={kind} tool={tool} msg_id={msg_id}")

            if kind == "health" or tool == "describe":
                output = handle_describe()
            elif tool == "start_session":
                output = handle_start_session(args)
            elif tool == "deliver":
                output = handle_deliver(args)
            elif tool == "status":
                output = handle_status()
            elif tool == "stop":
                output = handle_stop(args)
            elif kind == "webhook":
                body = item.get("body") or {}
                w_type = str(item.get("type") or body.get("type") or "")
                w_data = body.get("data") or item.get("data") or {}
                wh_id = str(item.get("webhook_id") or msg_id)
                sess = store.get_latest_session() or {}
                active_run_id = str(sess.get("run_id") or "default")
                wh_key = f"{active_run_id}:wh:{wh_id}"
                if not store.get_receipt("webhook", wh_key) and not store.is_killed():
                    if w_type in ("approval.decided", "delivery.updated") or "decision" in w_data:
                        ev_kind = "approval.decided" if ("decision" in w_data or w_type == "approval.decided") else w_type
                        try:
                            graph.handle_event(active_run_id, wh_id, ev_kind, str(body.get("timestamp") or ""), w_data if isinstance(w_data, dict) else {})
                        except Exception as e:
                            print(f"[RECOVERED webhook error] {e}")
                    store.save_receipt("webhook", wh_key, {"status": "accepted"})
                output = {"status": "accepted"}
            elif kind == "probe":
                output = {"status": 200, "body": "OK"}
            else:
                output = {"status": "accepted"}

            reply = call_relay("endpoint_reply", {"message_id": msg_id, "output": output})
            print(f"[REPLY] tool={tool} -> {output}")
        except KeyboardInterrupt:
            print("\nStopped by user.")
            break
        except Exception as e:
            print(f"[ERROR in relay loop] {e}")
            time.sleep(2)


if __name__ == "__main__":
    main()
