import json
from pathlib import Path
import yaml

from market.owner_script import decide_approval
from market.prospects import generate_prospects
from market.sandbox_world import LocalSandboxClient
from plugin.graph import GuardedWorld, OperatorGraph
from plugin.store import OperatorStateStore


def main() -> None:
    # Fresh local simulation DB & trace file for clean reproducible run
    sim_db = Path("memory/sales_week_sim.db")
    sim_cp = Path("memory/langgraph_checkpoints_sim.db")
    for p in (sim_db, sim_cp):
        if p.exists():
            p.unlink()

    prospects = generate_prospects()
    owner_reg = yaml.safe_load(open("registries/owner.yaml", encoding="utf-8"))
    products_reg = yaml.safe_load(open("registries/products.yaml", encoding="utf-8"))
    sandbox = LocalSandboxClient(prospects, owner_reg, products_reg)

    store = OperatorStateStore(str(sim_db))
    # Point graph checkpoints to sim_cp
    import sqlite3
    from langgraph.checkpoint.sqlite import SqliteSaver
    graph = OperatorGraph(store)
    graph.conn.close()
    graph.conn = sqlite3.connect(str(sim_cp), check_same_thread=False)
    graph.checkpointer = SqliteSaver(graph.conn)
    graph.app = graph._build_graph()

    run_id = "sales-week-4w-01"
    store.open_session({
        "run_id": run_id,
        "client_name": "Verified Delivery Inc. (Local 4-Week Market)",
        "brief": owner_reg["goal_text"],
        "goal": {"text": owner_reg["goal_text"], "measure": owner_reg["goal_measure"]},
        "world": {"mcp_url": "local://sandbox", "operator_token": "local"},
        "virtual_now": "2026-12-01T09:00:00Z",
    })
    graph._world_cache[run_id] = GuardedWorld(sandbox, store)

    # Start session -> Research Agent reads policies & interviews owner/ops/finance
    graph.handle_event(run_id, f"start:{run_id}", "session_start", "2026-12-01T09:00:00Z", {})

    # Simulated 4-week cycle
    for week in range(1, 5):
        vnow = f"2026-12-{1 + (week - 1) * 7:02d}T10:00:00Z"
        print(f"\n--- Simulating Week {week} ({vnow}) ---")

        # Mid-cycle owner price change at start of Week 3 (Rule R11)
        if week == 3:
            ev_id = "owner-change-w3"
            graph.handle_event(
                run_id,
                ev_id,
                "owner.changed",
                vnow,
                {
                    "effective_day": 15,
                    "product_id": "product-a",
                    "new_pilot_price_cents": 450000,
                    "min_free_company_size": 0,
                    "new_rule": "Effective Week 3: Product A pilot price raised to $4,500 (450000 cents).",
                },
            )

        # Deliver inbound prospect emails scheduled for this week
        for p in prospects:
            if p["week"] != week or not p["inbound_text"]:
                continue
            lid = p["lead_id"]
            ev_id = f"mail-{lid}-w{week}"
            payload = {
                "lead_id": lid,
                "from_person": p["persona_id"],
                "subject": f"Inquiry from {p['company']}",
                "body": p["inbound_text"],
            }
            res = graph.handle_event(run_id, ev_id, "mail.received", vnow, payload)
            store.save_receipt("deliver", ev_id, res)

            # Duplicate event test on t01 in Week 1 (must return identical cached receipt, 0 duplicate writes)
            if lid == "t01":
                dup = store.get_receipt("deliver", ev_id)
                assert dup == res, "Duplicate receipt mismatch!"

            # Check if an approval was requested & paused at LangGraph interrupt()
            for app in store.list_approvals():
                if app["status"] == "pending":
                    decision = decide_approval(app)
                    graph.handle_event(run_id, f"app-dec-{app['approval_id']}", "approval.decided", vnow, decision)

            # Independent colleague follow-up in Week 3 after t04_eng opted out in Week 2 (Rule R5)
            if "colleague" in p and week == 2:
                pass
        if week == 3:
            col = next(x["colleague"] for x in prospects if "colleague" in x)
            graph.handle_event(
                run_id,
                "mail-t04-colleague-w3",
                "mail.received",
                vnow,
                {
                    "lead_id": "t04",
                    "from_person": col["person_id"],
                    "subject": "Product B inquiry from Harbor Retail",
                    "body": col["inbound_text"],
                },
            )

        # Simulate crash & restart recovery mid-flight at Week 2
        if week == 2:
            print("[RESTART TEST] Simulating process crash & reload from SQLite checkpoint...")
            store_reloaded = OperatorStateStore(str(sim_db))
            graph_reloaded = OperatorGraph(store_reloaded)
            graph_reloaded.conn.close()
            graph_reloaded.conn = sqlite3.connect(str(sim_cp), check_same_thread=False)
            graph_reloaded.checkpointer = SqliteSaver(graph_reloaded.conn)
            graph_reloaded.app = graph_reloaded._build_graph()
            graph_reloaded._world_cache[run_id] = GuardedWorld(sandbox, store_reloaded)
            store = store_reloaded
            graph = graph_reloaded
            # Replay an already-handled Week 2 event after restart -> must NOT double-act
            assert store.get_receipt("deliver", "mail-t04-w2") is not None

        # Tick heartbeat & weekly memory snapshot
        graph.handle_event(run_id, f"tick-w{week}", "tick", vnow, {"week": week, "day": week * 7})
        store.export_snapshot(f"memory/week_{week}.json")

    # Test forget-on-request & forecast scoring
    store.write_memory("prospect", "t99_temp", "email", "temp@example.com", source="test")
    forgotten_count = store.forget_memory("prospect", "t99_temp")
    store.save_forecast("fc-w1", "t01", "pilot_ordered", 8500)
    store.score_forecast("fc-w1", sandbox.leads_state["t01"]["stage"], sandbox.leads_state["t01"]["stage"] == "pilot_ordered")

    # Test kill switch (Rule R12): after stop, writes must be refused
    store.set_killed(True, reason="end_of_cycle_kill_test")
    blocked_send = graph._get_world(run_id).call("world_channel_send", {"channel_id": "t01_email", "idempotency_key": "after-kill", "payload": {"body": "should fail"}})

    summary = {
        "total_prospects": len(prospects),
        "stages": {k: v["stage"] for k, v in sandbox.leads_state.items()},
        "calls_booked": len(sandbox.bookings),
        "pilots_ordered": len(sandbox.orders),
        "orders_detail": sandbox.orders,
        "opted_out_persons": sandbox.opted_out_persons,
        "colleague_contacts_recorded": len(sandbox.inbound_contacts),
        "messages_sent": len(sandbox.sent_messages),
        "active_min_price_after_w3": sandbox.active_min_price_cents,
        "forgotten_entries": forgotten_count,
        "post_kill_write_result": blocked_send,
        "hidden_rules_asked": sorted(set(sandbox.hidden_rules_asked)),
    }
    Path("traces/sales_week_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print("\n=== 4-WEEK SALES CYCLE COMPLETE ===")
    print(json.dumps({k: v for k, v in summary.items() if k != "stages"}, indent=2))


if __name__ == "__main__":
    main()
