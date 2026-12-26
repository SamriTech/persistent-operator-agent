import json
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class OperatorStateStore:
    """SQLite persistence for idempotency receipts, sessions, 3-scope memory,
    live owner policies/approvals, forecasts, and kill-switch state.
    """

    def __init__(self, db_path: str = "memory/operator_state.db"):
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(db_path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA synchronous = NORMAL;")
        self._init_schema()

    def _init_schema(self) -> None:
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS receipts (
                tool TEXT NOT NULL,
                idem_key TEXT NOT NULL,
                response_json TEXT NOT NULL,
                created_at TEXT NOT NULL,
                PRIMARY KEY (tool, idem_key)
            );
            CREATE TABLE IF NOT EXISTS sessions (
                run_id TEXT PRIMARY KEY,
                client_name TEXT,
                brief TEXT,
                goal_json TEXT,
                world_json TEXT,
                virtual_now TEXT,
                stopped INTEGER NOT NULL DEFAULT 0,
                stop_reason TEXT,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS runtime_flags (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS memory_entries (
                entry_id TEXT PRIMARY KEY,
                scope TEXT NOT NULL,          -- prospect | work | business
                entity_key TEXT NOT NULL,     -- e.g. lead_id / person_id / product_id / rule_id
                field_name TEXT NOT NULL,     -- e.g. thread_summary, commitments, opt_out, price
                value_json TEXT NOT NULL,
                source TEXT NOT NULL,
                created_at TEXT NOT NULL,
                replaced_by TEXT,
                forgotten INTEGER NOT NULL DEFAULT 0
            );
            CREATE INDEX IF NOT EXISTS idx_mem_lookup
                ON memory_entries(scope, entity_key, field_name, forgotten, replaced_by);

            CREATE TABLE IF NOT EXISTS owner_policy (
                policy_key TEXT PRIMARY KEY,
                value_json TEXT NOT NULL,
                version INTEGER NOT NULL DEFAULT 1,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS approvals (
                approval_id TEXT PRIMARY KEY,
                lead_id TEXT,
                subject TEXT,
                kind TEXT,
                amount_cents INTEGER,
                discount_pct INTEGER DEFAULT 0,
                status TEXT NOT NULL,         -- pending | approved | rejected
                decided_by TEXT,
                reason TEXT,
                policy_version INTEGER NOT NULL DEFAULT 1,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS forecasts (
                forecast_id TEXT PRIMARY KEY,
                lead_id TEXT,
                prediction TEXT NOT NULL,
                confidence_bp INTEGER NOT NULL,
                actual_outcome TEXT,
                score REAL,
                created_at TEXT NOT NULL
            );
            """
        )
        self.conn.commit()

    # --- Receipts & Sessions ---
    def get_receipt(self, tool: str, idem_key: str) -> Optional[dict[str, Any]]:
        row = self.conn.execute(
            "SELECT response_json FROM receipts WHERE tool = ? AND idem_key = ?",
            (tool, idem_key),
        ).fetchone()
        return json.loads(row["response_json"]) if row else None

    def save_receipt(self, tool: str, idem_key: str, response: dict[str, Any]) -> None:
        self.conn.execute(
            "INSERT OR IGNORE INTO receipts (tool, idem_key, response_json, created_at) VALUES (?, ?, ?, ?)",
            (tool, idem_key, json.dumps(response), utc_now()),
        )
        self.conn.commit()

    def open_session(self, args: dict[str, Any]) -> None:
        run_id = args.get("run_id", "default")
        already = self.conn.execute("SELECT 1 FROM sessions WHERE run_id = ?", (run_id,)).fetchone()
        if not already:
            # Fresh run: clear prior run's working memory/policy/approvals while keeping receipts keyed by run_id
            self.conn.executescript(
                "DELETE FROM memory_entries; DELETE FROM owner_policy; DELETE FROM approvals; DELETE FROM forecasts;"
            )
        self.conn.execute(
            """
            INSERT OR REPLACE INTO sessions
            (run_id, client_name, brief, goal_json, world_json, virtual_now, stopped, stop_reason, created_at)
            VALUES (?, ?, ?, ?, ?, ?, 0, NULL, ?)
            """,
            (
                run_id,
                args.get("client_name"),
                args.get("brief"),
                json.dumps(args.get("goal") or {}),
                json.dumps(args.get("world") or {}),
                args.get("virtual_now"),
                utc_now(),
            ),
        )
        self.set_killed(False, reason=None)
        self.conn.commit()

    def get_latest_session(self) -> Optional[dict[str, Any]]:
        row = self.conn.execute(
            "SELECT * FROM sessions ORDER BY created_at DESC LIMIT 1"
        ).fetchone()
        if not row:
            return None
        d = dict(row)
        d["goal"] = json.loads(d.pop("goal_json") or "{}")
        d["world"] = json.loads(d.pop("world_json") or "{}")
        return d

    def set_killed(self, killed: bool, reason: Optional[str] = None) -> None:
        self.conn.execute(
            "INSERT OR REPLACE INTO runtime_flags (key, value) VALUES ('killed', ?)",
            ("1" if killed else "0",),
        )
        if reason is not None:
            self.conn.execute(
                "INSERT OR REPLACE INTO runtime_flags (key, value) VALUES ('stop_reason', ?)",
                (reason,),
            )
        self.conn.commit()

    def is_killed(self) -> bool:
        row = self.conn.execute(
            "SELECT value FROM runtime_flags WHERE key = 'killed'"
        ).fetchone()
        return bool(row and row["value"] == "1")

    def has_active_session(self) -> bool:
        row = self.conn.execute(
            "SELECT COUNT(*) AS cnt FROM sessions WHERE stopped = 0"
        ).fetchone()
        return bool(row and row["cnt"] > 0)

    # --- 3-Scope Memory (with source, timestamp, replacement, forget) ---
    def write_memory(
        self,
        scope: str,
        entity_key: str,
        field_name: str,
        value: Any,
        source: str,
        timestamp: Optional[str] = None,
        replace_existing: bool = True,
    ) -> str:
        entry_id = f"mem_{uuid.uuid4().hex[:12]}"
        ts = timestamp or utc_now()
        if replace_existing:
            self.conn.execute(
                """
                UPDATE memory_entries
                SET replaced_by = ?
                WHERE scope = ? AND entity_key = ? AND field_name = ?
                  AND replaced_by IS NULL AND forgotten = 0
                """,
                (entry_id, scope, entity_key, field_name),
            )
        self.conn.execute(
            """
            INSERT INTO memory_entries
            (entry_id, scope, entity_key, field_name, value_json, source, created_at, replaced_by, forgotten)
            VALUES (?, ?, ?, ?, ?, ?, ?, NULL, 0)
            """,
            (entry_id, scope, entity_key, field_name, json.dumps(value), source, ts),
        )
        self.conn.commit()
        return entry_id

    def forget_memory(self, scope: str, entity_key: str, field_name: Optional[str] = None) -> int:
        if field_name:
            cur = self.conn.execute(
                "UPDATE memory_entries SET forgotten = 1 WHERE scope = ? AND entity_key = ? AND field_name = ?",
                (scope, entity_key, field_name),
            )
        else:
            cur = self.conn.execute(
                "UPDATE memory_entries SET forgotten = 1 WHERE scope = ? AND entity_key = ?",
                (scope, entity_key),
            )
        self.conn.commit()
        return cur.rowcount

    def get_active_memory(self, scope: str, entity_key: Optional[str] = None) -> dict[str, Any]:
        if entity_key is not None:
            rows = self.conn.execute(
                """
                SELECT entry_id, entity_key, field_name, value_json, source, created_at
                FROM memory_entries
                WHERE scope = ? AND entity_key = ? AND replaced_by IS NULL AND forgotten = 0
                ORDER BY created_at ASC
                """,
                (scope, entity_key),
            ).fetchall()
            return {
                r["field_name"]: {
                    "value": json.loads(r["value_json"]),
                    "source": r["source"],
                    "created_at": r["created_at"],
                    "entry_id": r["entry_id"],
                }
                for r in rows
            }
        rows = self.conn.execute(
            """
            SELECT entry_id, entity_key, field_name, value_json, source, created_at
            FROM memory_entries
            WHERE scope = ? AND replaced_by IS NULL AND forgotten = 0
            ORDER BY entity_key, created_at ASC
            """,
            (scope,),
        ).fetchall()
        out: dict[str, dict[str, Any]] = {}
        for r in rows:
            out.setdefault(r["entity_key"], {})[r["field_name"]] = {
                "value": json.loads(r["value_json"]),
                "source": r["source"],
                "created_at": r["created_at"],
                "entry_id": r["entry_id"],
            }
        return out

    def export_snapshot(self, out_path: str) -> None:
        rows = self.conn.execute(
            "SELECT * FROM memory_entries ORDER BY created_at ASC"
        ).fetchall()
        data = {
            "exported_at": utc_now(),
            "entries": [dict(r) for r in rows],
            "owner_policy": self.get_all_owner_policies(),
            "approvals": self.list_approvals(),
        }
        p = Path(out_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(data, indent=2), encoding="utf-8")

    # --- Live Owner Policy & Approvals (re-checked before action after interrupt) ---
    def set_owner_policy(self, key: str, value: Any) -> int:
        row = self.conn.execute(
            "SELECT version FROM owner_policy WHERE policy_key = ?", (key,)
        ).fetchone()
        ver = (row["version"] + 1) if row else 1
        self.conn.execute(
            "INSERT OR REPLACE INTO owner_policy (policy_key, value_json, version, updated_at) VALUES (?, ?, ?, ?)",
            (key, json.dumps(value), ver, utc_now()),
        )
        self.conn.commit()
        return ver

    def get_owner_policy(self, key: str, default: Any = None) -> tuple[Any, int]:
        row = self.conn.execute(
            "SELECT value_json, version FROM owner_policy WHERE policy_key = ?", (key,)
        ).fetchone()
        if not row:
            return default, 0
        return json.loads(row["value_json"]), int(row["version"])

    def get_all_owner_policies(self) -> dict[str, Any]:
        rows = self.conn.execute("SELECT policy_key, value_json, version, updated_at FROM owner_policy").fetchall()
        return {
            r["policy_key"]: {"value": json.loads(r["value_json"]), "version": r["version"], "updated_at": r["updated_at"]}
            for r in rows
        }

    def upsert_approval(
        self,
        approval_id: str,
        status: str,
        lead_id: Optional[str] = None,
        subject: Optional[str] = None,
        kind: str = "pilot_or_quote",
        amount_cents: Optional[int] = None,
        discount_pct: int = 0,
        decided_by: Optional[str] = None,
        reason: Optional[str] = None,
        policy_version: int = 1,
    ) -> None:
        self.conn.execute(
            """
            INSERT OR REPLACE INTO approvals
            (approval_id, lead_id, subject, kind, amount_cents, discount_pct, status, decided_by, reason, policy_version, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (approval_id, lead_id, subject, kind, amount_cents, discount_pct, status, decided_by, reason, policy_version, utc_now()),
        )
        self.conn.commit()

    def get_approval(self, approval_id: str) -> Optional[dict[str, Any]]:
        row = self.conn.execute("SELECT * FROM approvals WHERE approval_id = ?", (approval_id,)).fetchone()
        return dict(row) if row else None

    def list_approvals(self) -> list[dict[str, Any]]:
        return [dict(r) for r in self.conn.execute("SELECT * FROM approvals ORDER BY updated_at DESC").fetchall()]

    # --- Forecasts (learn from outcomes) ---
    def save_forecast(self, forecast_id: str, lead_id: str, prediction: str, confidence_bp: int) -> None:
        self.conn.execute(
            "INSERT OR REPLACE INTO forecasts (forecast_id, lead_id, prediction, confidence_bp, created_at) VALUES (?, ?, ?, ?, ?)",
            (forecast_id, lead_id, prediction, confidence_bp, utc_now()),
        )
        self.conn.commit()

    def score_forecast(self, forecast_id: str, actual_outcome: str, hit: bool) -> None:
        self.conn.execute(
            "UPDATE forecasts SET actual_outcome = ?, score = ? WHERE forecast_id = ?",
            (actual_outcome, 1.0 if hit else 0.0, forecast_id),
        )
        self.conn.commit()
